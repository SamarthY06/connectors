"""android_adb driver tests against a scripted adb: no device or adb binary needed."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

import pytest

from connector_hub.driver import Device, DriverError, Manifest, Unreachable
from connector_hub.drivers.android_adb import apps, parsers
from connector_hub.drivers.android_adb.adb import AdbResult
from connector_hub.drivers.android_adb.driver import AndroidAdbDriver
from connector_hub.loader import BUILTIN_DIR

ADDRESS = "10.0.0.7:5555"
DEVICE_ID = "android-0a1b2c3d4e5f"
PROPS = """model=Beam 3
manufacturer=Acme
android=14
serial=ABC123
device_name=Projector
if_wlan0=up 0a:1b:2c:3d:4e:5f
if_eth0=down 00:11:22:33:44:55
"""
MEDIA = """MEDIA SESSION SERVICE (dumpsys media_session)
  Sessions Stack - have 2 sessions:
    starboard com.google.android.youtube.tv/starboard (userId=0)
      package=com.google.android.youtube.tv
      active=true
      state=PlaybackState {state=PAUSED(2), position=19326, buffered position=0, speed=0.0}
      metadata: size=5, description=Big Buck Bunny, 60fps - Official Film, Blender, null
    BluetoothMediaBrowserService com.android.bluetooth/BluetoothMediaBrowserService (userId=0)
      package=com.android.bluetooth
      active=false
      state=PlaybackState {state=ERROR(7), position=0, buffered position=0, speed=0.0}
      metadata: null
"""
STATE = (
    "  mWakefulness=Awake\n@@\n"
    "  mCurrentFocus=null\n"
    "  mFocusedApp=ActivityRecord{cd1afe3 u0 com.netflix.mediaclient/.ui.Launch t62}\n@@\n"
    f"{MEDIA}@@\n"
    "[V] will get volume\n[V] volume is 12 in range [0..15]\n"
)
PACKAGES = """8 activities found:
  Activity #0:
    priority=0 preferredOrder=0 match=0x108000 specificIndex=-1 isDefault=true
    com.google.android.youtube.tv/com.google.android.apps.youtube.tv.activity.ShellActivity
  Activity #1:
    priority=0 preferredOrder=0 match=0x108000 specificIndex=-1 isDefault=false
    com.amazon.amazonvideo.livingroom/com.amazon.ignition.IgnitionActivity
package:com.netflix.mediaclient
package:com.google.android.youtube.tv
package:org.example.slideshow
"""


@dataclass
class FakeAdb:
    """Answers adb invocations from a table of `shell command substring -> output`."""

    online: set[str] = field(default_factory=lambda: {ADDRESS})
    props: str = PROPS
    outputs: dict[str, str] = field(default_factory=dict)
    calls: list[list[str]] = field(default_factory=list)

    async def run(self, args: Sequence[str], timeout: float = 10.0) -> AdbResult:
        self.calls.append(list(args))
        if args[0] == "connect":
            ok = args[1] in self.online
            return AdbResult(
                0, f"{'connected to' if ok else 'failed to connect to'} {args[1]}".encode()
            )
        if args[0] == "disconnect":
            return AdbResult(0)
        address, verb = args[1], args[2]
        if address not in self.online:
            return AdbResult(1, b"", f"error: device '{address}' not found")
        if verb == "exec-out":
            return AdbResult(0, b"\x89PNG fake image bytes")
        command = args[3]
        if "ro.product.model" in command:
            return AdbResult(0, self.props.encode())
        if command == "echo hub-ok":
            return AdbResult(0, b"hub-ok\n")
        for needle, output in self.outputs.items():
            if needle in command:
                return AdbResult(0, output.encode())
        return AdbResult(0)

    @property
    def shells(self) -> list[str]:
        return [c[3] for c in self.calls if c[2:3] == ["shell"] and c[3] != "echo hub-ok"]


@pytest.fixture
def adb() -> FakeAdb:
    return FakeAdb(outputs={"query-activities": PACKAGES, "--get": "volume is 12 in range [0..15]"})


@pytest.fixture
def open_ports() -> set[str]:
    return {"10.0.0.7"}


@pytest.fixture
def driver(adb: FakeAdb, open_ports: set[str]) -> AndroidAdbDriver:
    async def port_open(host: str, port: int) -> bool:
        return host in open_ports

    async def no_arp(host: str) -> str | None:
        return None

    return AndroidAdbDriver(
        Manifest.load(BUILTIN_DIR / "android_adb" / "manifest.toml"),
        adb=adb,
        port_open=port_open,
        local_hosts=lambda: [f"10.0.0.{n}" for n in range(1, 255)],
        arp_mac=no_arp,
    )


@pytest.fixture
def device() -> Device:
    return Device(id=DEVICE_ID, name="projector", driver="android_adb", address=ADDRESS)


# ---- discovery and connection ----------------------------------------------------------


async def test_discover_sweeps_and_identifies_by_mac(
    driver: AndroidAdbDriver, adb: FakeAdb
) -> None:
    (found,) = await driver.discover([])
    assert found.id == DEVICE_ID and found.address == ADDRESS and found.name == "Projector"
    assert found.info == {"model": "Beam 3", "manufacturer": "Acme", "android": "14", "kind": "tv"}
    assert "touch" not in (found.capabilities or {}) and not found.strict
    assert [c for c in adb.calls if c[0] == "connect"] == [["connect", ADDRESS]]  # open ports only


async def test_discover_probes_remembered_addresses_outside_the_subnet(
    driver: AndroidAdbDriver, adb: FakeAdb, open_ports: set[str], device: Device
) -> None:
    device.address = "172.16.0.9:5555"
    open_ports.add("172.16.0.9")
    adb.online.add("172.16.0.9:5555")
    found = await driver.discover([device])
    assert [d.id for d in found] == [DEVICE_ID]  # same hardware seen twice is one device


async def test_identity_falls_back_to_arp_then_serial(
    driver: AndroidAdbDriver, adb: FakeAdb
) -> None:
    adb.props = "model=Beam 3\nserial=ABC123\nif_wlan0= \nif_eth0= \n"
    assert (await driver.discover([]))[0].id == "android-abc123"

    async def arp(host: str) -> str | None:
        return "8:3a:8d:64:80:f0"

    driver._arp_mac = arp
    assert (await driver.discover([]))[0].id == "android-083a8d6480f0"


async def test_connect_rejects_a_different_device_on_the_old_address(
    driver: AndroidAdbDriver, device: Device
) -> None:
    device.id = "android-ffffffffffff"
    with pytest.raises(Unreachable, match="different device"):
        await driver.connect(device)


async def test_connect_fails_fast_when_the_port_is_closed(
    driver: AndroidAdbDriver, adb: FakeAdb, open_ports: set[str], device: Device
) -> None:
    open_ports.clear()
    with pytest.raises(Unreachable, match="nothing answers"):
        await driver.connect(device)
    assert adb.calls == []


async def test_connect_is_cheap_once_verified_and_health_tracks_it(
    driver: AndroidAdbDriver, adb: FakeAdb, device: Device
) -> None:
    assert await driver.health(device) is False  # never connected
    await driver.connect(device)
    adb.calls.clear()
    await driver.connect(device)
    assert adb.calls == [["-s", ADDRESS, "shell", "echo hub-ok"]]
    assert await driver.health(device) is True
    adb.online.clear()
    assert await driver.health(device) is False


async def test_transport_errors_surface_as_unreachable(
    driver: AndroidAdbDriver, adb: FakeAdb, device: Device
) -> None:
    await driver.connect(device)
    adb.online.clear()
    with pytest.raises(Unreachable, match="not found"):
        await driver.act(device, "media", "pause", {})


# ---- actions ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("capability", "action", "args", "command"),
    [
        ("media", "pause", {}, "input keyevent 127"),
        ("media", "toggle", {}, "input keyevent 85"),
        ("media", "seek", {"seconds": -30}, "input keyevent 89 89 89"),
        ("navigate", "down", {"times": 3}, "input keyevent 20 20 20"),
        ("navigate", "home", {}, "input keyevent 3"),
        ("power", "sleep", {}, "input keyevent 223"),
        ("power", "on", {}, "input keyevent 224"),
        ("text", "type", {"text": "hello world"}, "input text hello%sworld"),
        (
            "text",
            "type",
            {"text": "it's; rm -rf $HOME", "enter": True},
            "input text 'it'\"'\"'s;%srm%s-rf%s$HOME'; input keyevent 66",
        ),
        ("apps", "close", {"app": "netflix"}, "am force-stop com.netflix.mediaclient"),
        (
            "open",
            "url",
            {"url": "https://example.com/a?b=1&c=2"},
            "am start -a android.intent.action.VIEW -d 'https://example.com/a?b=1&c=2' 2>&1",
        ),
        (
            "open",
            "url",
            {"url": "https://example.com", "app": "youtube"},
            "am start -a android.intent.action.VIEW -d https://example.com "
            "com.google.android.youtube.tv 2>&1",
        ),
        (
            "open",
            "search",
            {"query": "lofi beats", "app": "yt"},
            "am start -a android.intent.action.VIEW -d "
            "'https://www.youtube.com/results?search_query=lofi+beats' "
            "com.google.android.youtube.tv 2>&1",
        ),
        (
            "open",
            "search",
            {"query": "cats"},
            "am start -a android.search.action.GLOBAL_SEARCH --es query cats 2>&1",
        ),
    ],
)
async def test_actions_send_the_right_command(
    driver: AndroidAdbDriver,
    adb: FakeAdb,
    device: Device,
    capability: str,
    action: str,
    args: dict[str, object],
    command: str,
) -> None:
    await driver.act(device, capability, action, args)
    assert adb.shells[-1] == command


async def test_volume(driver: AndroidAdbDriver, adb: FakeAdb, device: Device) -> None:
    result = await driver.act(device, "volume", "set", {"level": 50})
    assert adb.shells[-1].startswith("cmd media_session volume --stream 3 --set 8 ")  # 50% of 15
    assert result == {"volume": {"level": 80, "raw": 12, "raw_max": 15}}
    await driver.act(device, "volume", "down", {"steps": 2})
    assert adb.shells[-1].startswith("input keyevent 25 25 ")


async def test_apps_list_open_and_unknown(
    driver: AndroidAdbDriver, adb: FakeAdb, device: Device
) -> None:
    listed = await driver.act(device, "apps", "list", {})
    assert listed == {
        "apps": [
            {"name": "netflix", "package": "com.netflix.mediaclient"},
            {"name": "prime video", "package": "com.amazon.amazonvideo.livingroom"},
            {"name": "slideshow", "package": "org.example.slideshow"},
            {"name": "youtube", "package": "com.google.android.youtube.tv"},
        ]
    }
    opened = await driver.act(device, "apps", "open", {"app": "Prime"})
    assert opened == {"app": "prime video", "package": "com.amazon.amazonvideo.livingroom"}
    assert adb.shells[-1].startswith("monkey -p com.amazon.amazonvideo.livingroom ")
    with pytest.raises(DriverError, match="no app matching 'hulu'"):
        await driver.act(device, "apps", "open", {"app": "hulu"})


async def test_bad_arguments_are_explained(driver: AndroidAdbDriver, device: Device) -> None:
    with pytest.raises(DriverError, match="needs args.text"):
        await driver.act(device, "text", "type", {})
    with pytest.raises(DriverError, match="ASCII"):
        await driver.act(device, "text", "type", {"text": "café"})
    with pytest.raises(DriverError, match="0 to 100"):
        await driver.act(device, "volume", "set", {"level": "loud"})
    with pytest.raises(DriverError, match="not supported"):
        await driver.act(device, "open", "search", {"query": "x", "app": "prime"})


async def test_failed_intent_is_reported(
    driver: AndroidAdbDriver, adb: FakeAdb, device: Device
) -> None:
    adb.outputs["am start"] = (
        "Starting: Intent\nError: Activity not started, unable to resolve Intent"
    )
    with pytest.raises(DriverError, match="unable to resolve"):
        await driver.act(device, "open", "url", {"url": "foo://bar"})


# ---- state / observe / run -------------------------------------------------------------


async def test_state(driver: AndroidAdbDriver, adb: FakeAdb, device: Device) -> None:
    adb.outputs = {"mWakefulness": STATE}
    assert await driver.state(device) == {
        "awake": True,
        "power": "awake",
        "app": {"name": "netflix", "package": "com.netflix.mediaclient"},
        "media": {
            "app": "youtube",
            "status": "paused",
            "position_s": 19,
            "title": "Big Buck Bunny, 60fps - Official Film",
            "artist": "Blender",
        },
        "volume": {"level": 80, "raw": 12, "raw_max": 15},
    }


async def test_observe_and_run(driver: AndroidAdbDriver, adb: FakeAdb, device: Device) -> None:
    assert (await driver.observe(device)).startswith(b"\x89PNG")
    adb.outputs["getprop"] = "14\n"
    result = await driver.run(device, "getprop ro.build.version.release", timeout=5)
    assert (result.stdout, result.exit_code, result.timed_out) == ("14\n", 0, False)


# ---- pure helpers ----------------------------------------------------------------------


def test_parsers_handle_missing_data() -> None:
    assert parsers.parse_media("no sessions here") is None
    assert parsers.parse_volume("Unknown command") is None
    assert parsers.parse_foreground("mCurrentFocus=null") is None
    assert parsers.parse_awake("") is None
    assert parsers.normalize_mac("00:00:00:00:00:00") is None
    assert parsers.normalize_mac("not a mac") is None


def test_playing_session_wins() -> None:
    text = MEDIA.replace("state=ERROR(7)", "state=PLAYING(3)").replace(
        "active=false", "active=true"
    )
    media = parsers.parse_media(text)
    assert media is not None and media["app"] == "com.android.bluetooth"


def test_app_resolution() -> None:
    packages = ["com.google.android.youtube", "com.google.android.youtube.tv", "org.videolan.vlc"]
    assert apps.resolve_app("YouTube", packages) == "com.google.android.youtube.tv"
    assert apps.resolve_app("org.videolan.vlc", packages) == "org.videolan.vlc"
    assert apps.resolve_app("videolan", packages) == "org.videolan.vlc"
    assert apps.resolve_app("netflix", packages) is None


# ---- phones: wireless debugging on a changing port, touch, strict ---------------------------

PHONE_PROPS = """model=Phone X
manufacturer=Acme
android=14
serial=SER123
characteristics=phone
if_wlan0=
"""
PHONE_MAC = "aabbccddeeff"
PHONE_ID = f"android-{PHONE_MAC}"


def _phone_driver(
    adb: FakeAdb, open_now: dict[str, list[int]], moved_to: str | None = None
) -> AndroidAdbDriver:
    async def port_open(host: str, port: int) -> bool:
        return port in open_now.get(host, [])

    async def arp(host: str) -> str | None:
        return "aa:bb:cc:dd:ee:ff"

    async def open_ports(host: str, ports: range) -> list[int]:
        return [p for p in open_now.get(host, []) if p in ports]

    async def host_for_mac(mac: str) -> str | None:
        return moved_to

    return AndroidAdbDriver(
        Manifest.load(BUILTIN_DIR / "android_adb" / "manifest.toml"),
        adb=adb,
        port_open=port_open,
        local_hosts=lambda: [],
        arp_mac=arp,
        open_ports=open_ports,
        host_for_mac=host_for_mac,
    )


async def test_probe_identifies_a_phone_as_strict_with_touch() -> None:
    adb = FakeAdb(online={"10.0.0.9:39999"}, props=PHONE_PROPS)
    found = await _phone_driver(adb, {"10.0.0.9": [39999]}).probe("10.0.0.9:39999")
    assert found is not None and found.id == PHONE_ID
    assert found.strict and found.info["kind"] == "phone"
    assert "touch" in (found.capabilities or {})


async def test_discover_follows_a_phone_to_its_new_port() -> None:
    adb = FakeAdb(online={"10.0.0.9:41234"}, props=PHONE_PROPS)
    driver = _phone_driver(adb, {"10.0.0.9": [41234]})
    known = Device(id=PHONE_ID, name="phone", driver="android_adb", address="10.0.0.9:39999")
    (found,) = await driver.discover([known])
    assert found.id == PHONE_ID and found.address == "10.0.0.9:41234"


async def test_discover_follows_a_phone_to_a_new_host() -> None:
    adb = FakeAdb(online={"10.0.0.30:40000"}, props=PHONE_PROPS)
    driver = _phone_driver(adb, {"10.0.0.30": [40000]}, moved_to="10.0.0.30")
    known = Device(id=PHONE_ID, name="phone", driver="android_adb", address="10.0.0.9:39999")
    (found,) = await driver.discover([known])
    assert found.address == "10.0.0.30:40000"


async def test_touch_uses_fractions_of_the_current_screen() -> None:
    adb = FakeAdb(
        online={"10.0.0.9:39999"}, props=PHONE_PROPS, outputs={"wm size": "cur=1080x2408\n"}
    )
    driver = _phone_driver(adb, {"10.0.0.9": [39999]})
    phone = Device(id=PHONE_ID, name="phone", driver="android_adb", address="10.0.0.9:39999")
    await driver.act(phone, "touch", "tap", {"x": 0.5, "y": 1})
    await driver.act(phone, "touch", "swipe", {"x1": 0.5, "y1": 0.8, "x2": 0.5, "y2": 0.2})
    assert adb.shells[-3] == "input tap 540 2407"
    assert adb.shells[-1] == "input swipe 540 1926 540 481 300"
    with pytest.raises(DriverError):
        await driver.act(phone, "touch", "tap", {"x": 540, "y": 1200})


def test_parse_screen_size_falls_back_to_wm_size() -> None:
    assert parsers.parse_screen_size("Physical size: 1024x600\nOverride size: 1280x720") == (
        1280,
        720,
    )
    assert parsers.parse_screen_size("nothing") is None

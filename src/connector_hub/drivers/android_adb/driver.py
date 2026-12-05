"""android_adb driver: control Android TVs / projectors / boxes over network adb."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shlex
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote_plus

from connector_hub.driver import (
    Device,
    Discovered,
    Driver,
    DriverError,
    Manifest,
    RunResult,
    Unreachable,
)

from . import apps, netscan, parsers
from .adb import Adb, AdbResult, AdbRunner

log = logging.getLogger(__name__)

PORT = 5555
# Wireless debugging (Android 11+) listens on a random port that changes when it is re-enabled.
TLS_PORTS = range(30000, 50000)
ID_PREFIX = "android"
_SWEEP_CONCURRENCY = 128
_MARK = "@@"
_TRANSPORT_ERRORS = re.compile(
    r"device offline|error: device .*not found|error: closed|no devices/emulators"
    r"|device unauthorized|cannot connect|connection reset|error: protocol fault",
    re.IGNORECASE,
)

KEYS = {
    "power": {"on": 224, "wake": 224, "off": 223, "sleep": 223},
    "volume": {"up": 24, "down": 25, "mute": 164},
    "media": {"play": 126, "pause": 127, "toggle": 85, "next": 87, "previous": 88, "stop": 86},
    "navigate": {
        "up": 19,
        "down": 20,
        "left": 21,
        "right": 22,
        "ok": 23,
        "back": 4,
        "home": 3,
        "menu": 82,
    },
}
_KEY_FAST_FORWARD, _KEY_REWIND, _KEY_ENTER = 90, 89, 66
_SEEK_STEP_S = 10

_VOLUME_GET = "cmd media_session volume --stream 3 --get"
_PROPS_SCRIPT = (
    "echo model=$(getprop ro.product.model); "
    "echo manufacturer=$(getprop ro.product.manufacturer); "
    "echo android=$(getprop ro.build.version.release); "
    "echo serial=$(getprop ro.serialno); "
    "echo characteristics=$(getprop ro.build.characteristics); "
    "echo device_name=$(settings get global device_name 2>/dev/null); "
    "for i in wlan0 eth0; do "
    'echo "if_$i=$(cat /sys/class/net/$i/operstate 2>/dev/null) '
    '$(cat /sys/class/net/$i/address 2>/dev/null)"; done'
)
_STATE_SCRIPT = (
    f"dumpsys power | grep mWakefulness=; echo {_MARK}; "
    f"dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'; echo {_MARK}; "
    f"dumpsys media_session; echo {_MARK}; {_VOLUME_GET} 2>&1"
)
_LAUNCHERS = " ".join(
    f"cmd package query-activities --brief -a android.intent.action.MAIN -c {category};"
    for category in (
        "android.intent.category.LEANBACK_LAUNCHER",
        "android.intent.category.LAUNCHER",
    )
)


def _count(args: dict[str, Any], key: str, limit: int = 20) -> int:
    try:
        return max(1, min(int(args.get(key, 1)), limit))
    except (TypeError, ValueError) as exc:
        raise DriverError(f"'{key}' must be a whole number") from exc


def _need(args: dict[str, Any], key: str) -> str:
    value = args.get(key)
    if value is None or str(value) == "":
        raise DriverError(f"this action needs args.{key}")
    return str(value)


class AndroidAdbDriver(Driver):
    def __init__(
        self,
        manifest: Manifest,
        adb: AdbRunner | None = None,
        port_open: Callable[[str, int], Awaitable[bool]] = netscan.port_open,
        local_hosts: Callable[[], list[str]] = netscan.local_hosts,
        arp_mac: Callable[[str], Awaitable[str | None]] = netscan.arp_mac,
        open_ports: Callable[[str, range], Awaitable[list[int]]] = netscan.open_ports,
        host_for_mac: Callable[[str], Awaitable[str | None]] = netscan.host_for_mac,
    ) -> None:
        super().__init__(manifest)
        self.adb: AdbRunner = adb or Adb()
        self._port_open = port_open
        self._local_hosts = local_hosts
        self._arp_mac = arp_mac
        self._open_ports = open_ports
        self._host_for_mac = host_for_mac
        self._verified: dict[str, str] = {}  # address -> device id confirmed on that address

    # ---- discovery and connection ----------------------------------------------------

    async def discover(self, known: list[Device]) -> list[Discovered]:
        # Remembered addresses first (they may be outside the swept subnet), then the /24.
        hosts = [d.address.rpartition(":")[0] for d in known if d.address.endswith(f":{PORT}")]
        hosts = list(dict.fromkeys(hosts + self._local_hosts()))
        gate = asyncio.Semaphore(_SWEEP_CONCURRENCY)

        async def probe(host: str) -> Discovered | None:
            async with gate:
                if not await self._port_open(host, PORT):
                    return None
            return await self._identify(f"{host}:{PORT}")

        found = await asyncio.gather(*(probe(h) for h in hosts))
        unique = {d.id: d for d in found if d}
        # Devices on a changing port (wireless debugging) are not found by the 5555 sweep.
        for device in known:
            if device.id in unique or device.address.endswith(f":{PORT}"):
                continue
            if moved := await self._relocate(device):
                unique[moved.id] = moved
        log.info("android_adb: swept %d hosts, found %d device(s)", len(hosts), len(unique))
        return list(unique.values())

    async def _relocate(self, device: Device) -> Discovered | None:
        """Find a remembered wireless-debugging device again: same port, new port, or new host."""
        host, _, port = device.address.rpartition(":")
        if port.isdigit() and await self._port_open(host, int(port)):
            found = await self._identify(device.address)
            if found and found.id == device.id:
                return found
        hosts = [host]
        moved = await self._host_for_mac(device.id.removeprefix(f"{ID_PREFIX}-"))
        if moved and moved != host:
            hosts.insert(0, moved)
        for candidate in hosts:
            for open_port in await self._open_ports(candidate, TLS_PORTS):
                found = await self._identify(f"{candidate}:{open_port}")
                if found and found.id == device.id:
                    return found
        return None

    async def probe(self, address: str) -> Discovered | None:
        return await self._identify(address)

    async def _identify(self, address: str) -> Discovered | None:
        """`adb connect` to an address and read who is there. None if it is not usable."""
        result = await self.adb.run(["connect", address], timeout=8)
        if "connected to" not in result.text + result.stderr:
            log.debug("adb connect %s: %s", address, (result.text + result.stderr).strip())
            return None
        result = await self.adb.run(["-s", address, "shell", _PROPS_SCRIPT], timeout=8)
        if not result.ok:
            if "unauthorized" in result.stderr:
                log.warning(
                    "%s refused debugging: accept the 'Allow debugging' prompt on its screen "
                    "(tick 'Always allow') and scan again",
                    address,
                )
            await self.adb.run(["disconnect", address], timeout=4)
            return None
        props = parsers.parse_props(result.text)
        hardware = (
            parsers.pick_mac(props)
            or parsers.normalize_mac(await self._arp_mac(address.rpartition(":")[0]) or "")
            or props.get("serial")
        )
        if not hardware:
            return None
        device_id = f"{ID_PREFIX}-{hardware.lower()}"
        self._verified[address] = device_id
        info = {k: v for k, v in props.items() if k in ("model", "manufacturer", "android")}
        # Phones and tablets are personal: touch input, and strict mode for raw commands.
        characteristics = props.get("characteristics", "")
        personal = "phone" in characteristics or "tablet" in characteristics
        info["kind"] = "phone" if personal else "tv"
        capabilities = {
            name: actions
            for name, actions in self.manifest.capabilities.items()
            if personal or name != "touch"
        }
        name = props.get("device_name") or props.get("model") or "Android device"
        return Discovered(
            id=device_id,
            address=address,
            name=name,
            info=info,
            capabilities=capabilities,
            strict=personal,
        )

    async def _ping(self, address: str) -> bool:
        result = await self.adb.run(["-s", address, "shell", "echo hub-ok"], timeout=4)
        return result.ok and "hub-ok" in result.text

    async def connect(self, device: Device) -> None:
        address = device.address
        host, _, port = address.rpartition(":")
        if not await self._port_open(host, int(port)):  # fail fast when it is off
            self._verified.pop(address, None)
            raise Unreachable(f"nothing answers at its last address {address}")
        if self._verified.get(address) == device.id and await self._ping(address):
            return
        self._verified.pop(address, None)
        # A failed identify drops the (possibly stale) transport, so the retry starts clean.
        found = await self._identify(address) or await self._identify(address)
        if found is None:
            raise Unreachable(f"could not open a debugging session with {address}")
        if found.id != device.id:
            raise Unreachable(f"{address} now belongs to a different device")

    async def health(self, device: Device) -> bool:
        return self._verified.get(device.address) == device.id and await self._ping(device.address)

    # ---- plumbing --------------------------------------------------------------------

    async def _adb(self, device: Device, args: list[str], timeout: float = 10.0) -> AdbResult:
        result = await self.adb.run(["-s", device.address, *args], timeout=timeout)
        if not result.ok and _TRANSPORT_ERRORS.search(result.stderr):
            self._verified.pop(device.address, None)
            raise Unreachable(result.stderr.strip())
        return result

    async def _shell(self, device: Device, command: str, timeout: float = 10.0) -> str:
        result = await self._adb(device, ["shell", command], timeout)
        if result.timed_out:
            raise Unreachable("the device did not answer in time")
        return result.text

    async def _keys(self, device: Device, code: int, times: int = 1) -> None:
        await self._shell(device, "input keyevent " + " ".join([str(code)] * times))

    async def _start(self, device: Device, intent: str) -> None:
        out = await self._shell(device, f"am start {intent} 2>&1")
        if "Error" in out or "unable to resolve" in out:
            raise DriverError(f"the device could not handle that: {out.strip().splitlines()[-1]}")

    async def _packages(self, device: Device) -> list[str]:
        """Launchable + user-installed packages."""
        text = await self._shell(device, f"{_LAUNCHERS} pm list packages -3", timeout=15)
        return parsers.parse_packages(text)

    async def _package(self, device: Device, app: str) -> str:
        package = apps.resolve_app(app, await self._packages(device))
        if package is None:
            raise DriverError(f"no app matching '{app}' is installed; use apps.list to see them")
        return package

    async def _foreground(self, device: Device) -> str | None:
        text = await self._shell(device, "dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'")
        return parsers.parse_foreground(text)

    # ---- state -----------------------------------------------------------------------

    async def state(self, device: Device) -> dict[str, Any]:
        text = await self._shell(device, _STATE_SCRIPT, timeout=15)
        power, window, media, volume = (text.split(_MARK) + [""] * 4)[:4]
        wakefulness = parsers.parse_awake(power)
        package = parsers.parse_foreground(window)
        now_playing = parsers.parse_media(media)
        if now_playing:
            now_playing["app"] = apps.friendly_name(now_playing["app"])
        return {
            "awake": wakefulness == "awake" if wakefulness else None,
            "power": wakefulness,
            "app": {"name": apps.friendly_name(package), "package": package} if package else None,
            "media": now_playing,
            "volume": parsers.parse_volume(volume),
        }

    # ---- actions ---------------------------------------------------------------------

    async def act(
        self, device: Device, capability: str, action: str, args: dict[str, Any]
    ) -> dict[str, Any] | None:
        handler = getattr(self, f"_act_{capability}")
        result: dict[str, Any] | None = await handler(device, action, args)
        return result

    async def _act_power(self, device: Device, action: str, args: dict[str, Any]) -> None:
        await self._keys(device, KEYS["power"][action])

    async def _act_navigate(self, device: Device, action: str, args: dict[str, Any]) -> None:
        await self._keys(device, KEYS["navigate"][action], _count(args, "times"))

    async def _act_media(
        self, device: Device, action: str, args: dict[str, Any]
    ) -> dict[str, Any] | None:
        if action != "seek":
            await self._keys(device, KEYS["media"][action])
            return None
        try:
            seconds = float(_need(args, "seconds"))
        except ValueError as exc:
            raise DriverError("'seconds' must be a number") from exc
        presses = max(1, min(round(abs(seconds) / _SEEK_STEP_S), 30))
        await self._keys(device, _KEY_FAST_FORWARD if seconds >= 0 else _KEY_REWIND, presses)
        return {"note": f"sent {presses} skip key press(es); the step size depends on the app"}

    async def _act_volume(
        self, device: Device, action: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        if action == "set":
            try:
                level = max(0, min(int(float(_need(args, "level"))), 100))
            except ValueError as exc:
                raise DriverError("'level' must be a number from 0 to 100") from exc
            current = parsers.parse_volume(await self._shell(device, f"{_VOLUME_GET} 2>&1"))
            if current is None:
                raise DriverError("this device does not report its volume range")
            raw = round(level * current["raw_max"] / 100)
            command = f"cmd media_session volume --stream 3 --set {raw}"
        else:
            times = 1 if action == "mute" else _count(args, "steps")
            command = "input keyevent " + " ".join([str(KEYS["volume"][action])] * times)
        text = await self._shell(device, f"{command} >/dev/null 2>&1; {_VOLUME_GET} 2>&1")
        return {"volume": parsers.parse_volume(text)}

    async def _act_apps(self, device: Device, action: str, args: dict[str, Any]) -> dict[str, Any]:
        if action == "list":
            packages = await self._packages(device)
            listed = [{"name": apps.friendly_name(p), "package": p} for p in packages]
            return {"apps": sorted(listed, key=lambda a: a["name"])}
        if action == "close" and not args.get("app"):
            package = await self._foreground(device)
            if package is None:
                raise DriverError("no app is in the foreground")
        else:
            package = await self._package(device, _need(args, "app"))
        if action == "close":
            await self._shell(device, f"am force-stop {shlex.quote(package)}")
        else:
            out = await self._shell(
                device,
                f"monkey -p {shlex.quote(package)} -c android.intent.category.LEANBACK_LAUNCHER "
                "-c android.intent.category.LAUNCHER 1 2>&1",
            )
            if "No activities found" in out or "Error" in out:
                raise DriverError(f"{package} could not be launched")
        return {"app": apps.friendly_name(package), "package": package}

    async def _act_text(self, device: Device, action: str, args: dict[str, Any]) -> None:
        text = _need(args, "text")
        if not text.isascii() or "\n" in text:
            raise DriverError("only single-line ASCII text can be typed on this device")
        # `input text` treats %s as a space; quoting protects everything else from the shell.
        command = "input text " + shlex.quote(text.replace(" ", "%s"))
        if args.get("enter"):
            command += f"; input keyevent {_KEY_ENTER}"
        await self._shell(device, command)

    async def _act_touch(self, device: Device, action: str, args: dict[str, Any]) -> None:
        text = await self._shell(
            device, "dumpsys window displays | grep -o 'cur=[0-9]*x[0-9]*'; wm size"
        )
        size = parsers.parse_screen_size(text)
        if size is None:
            raise DriverError("could not read the screen size of this device")

        def point(x_key: str, y_key: str) -> str:
            try:
                x, y = float(_need(args, x_key)), float(_need(args, y_key))
            except ValueError as exc:
                raise DriverError(f"'{x_key}' and '{y_key}' must be numbers from 0 to 1") from exc
            if not (0 <= x <= 1 and 0 <= y <= 1):
                raise DriverError(f"'{x_key}' and '{y_key}' are fractions of the screen (0 to 1)")
            return f"{round(x * (size[0] - 1))} {round(y * (size[1] - 1))}"

        def millis(default: int) -> int:
            try:
                return max(1, min(int(float(args.get("ms", default))), 5000))
            except (TypeError, ValueError) as exc:
                raise DriverError("'ms' must be a number of milliseconds") from exc

        if action == "tap":
            command = f"input tap {point('x', 'y')}"
        elif action == "long_press":
            where = point("x", "y")
            command = f"input swipe {where} {where} {millis(800)}"
        else:
            command = f"input swipe {point('x1', 'y1')} {point('x2', 'y2')} {millis(300)}"
        await self._shell(device, command)

    async def _act_open(self, device: Device, action: str, args: dict[str, Any]) -> dict[str, Any]:
        package = await self._package(device, str(args["app"])) if args.get("app") else None
        if action == "url":
            url = _need(args, "url")
        else:
            query = _need(args, "query")
            if package is None:
                # No app named: try the system search UIs, then fall back to a web search.
                extra = f"--es query {shlex.quote(query)}"
                web = shlex.quote(f"https://www.google.com/search?q={quote_plus(query)}")
                attempts = [
                    f"-a android.search.action.GLOBAL_SEARCH {extra}",
                    f"-a android.intent.action.WEB_SEARCH {extra}",
                    f"-a android.intent.action.VIEW -d {web}",
                ]
                for attempt in attempts[:-1]:
                    with contextlib.suppress(DriverError):
                        await self._start(device, attempt)
                        return {"searched": query}
                await self._start(device, attempts[-1])
                return {"searched": query}
            found = apps.search_url(package, query)
            if found is None:
                raise DriverError(
                    f"search inside {apps.friendly_name(package)} is not supported; open the app "
                    "and use navigate + text instead"
                )
            url = found
        target = f" {shlex.quote(package)}" if package else ""
        await self._start(device, f"-a android.intent.action.VIEW -d {shlex.quote(url)}{target}")
        return {"opened": url, **({"package": package} if package else {})}

    # ---- observe / run ---------------------------------------------------------------

    async def observe(self, device: Device) -> bytes:
        result = await self._adb(device, ["exec-out", "screencap", "-p"], timeout=20)
        if not result.stdout.startswith(b"\x89PNG"):
            raise DriverError("the device did not return a screenshot (it may be asleep)")
        return result.stdout

    async def run(self, device: Device, command: str, timeout: float) -> RunResult:
        result = await self._adb(device, ["shell", command], timeout)
        return RunResult(result.text, result.stderr, result.returncode, result.timed_out)

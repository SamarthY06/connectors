from __future__ import annotations

import io

import pytest
from conftest import FAKE_ID, approve
from PIL import Image

from connector_hub.drivers.fake.driver import FakeDriver
from connector_hub.hub import OUTPUT_CAP, Hub, HubError, to_jpeg


async def test_new_devices_are_listed_but_unusable_until_approved(hub: Hub) -> None:
    found = await hub.scan()
    assert found == [{"id": FAKE_ID, "name": "Fake", "new": True, "approved": False}]
    (entry,) = await hub.devices()
    assert entry["approved"] is False and entry["reachable"] is True
    assert "connectors approve fake-aabbccddeeff" in entry["note"]
    for call in (
        hub.act("fake", "media", "play"),
        hub.run("fake", "echo hi"),
        hub.observe("fake"),
        hub.state("fake"),
    ):
        with pytest.raises(HubError, match="not approved"):
            await call


async def test_devices_describes_capabilities(hub: Hub) -> None:
    await approve(hub)
    (entry,) = await hub.devices()
    assert entry["name"] == "projector" and entry["approved"] is True
    assert entry["capabilities"]["media"] == ["play", "pause"]
    assert entry["risky_actions"] == ["power.off"]
    assert entry["can_observe"] and entry["can_run"]


async def test_act_and_state(hub: Hub, fake: FakeDriver) -> None:
    await approve(hub)
    result = await hub.act("the Projector", "media", "play")
    assert result == {"ok": True, "device": "projector", "did": "media.play"}
    assert (await hub.act("projector", "volume", "set", {"level": 40}))["volume"] == {"level": 40}
    state = await hub.state("projector")
    assert state["media"] == {"status": "playing"} and state["volume"] == {"level": 40}
    assert fake.world[FAKE_ID].log == ["media.play", "volume.set"]


async def test_act_rejects_unknown_vocabulary(hub: Hub) -> None:
    await approve(hub)
    with pytest.raises(HubError, match="no 'navigate' capability"):
        await hub.act("projector", "navigate", "up")
    with pytest.raises(HubError, match="Valid: play, pause"):
        await hub.act("projector", "media", "rewind")


async def test_risky_actions_need_confirmation(hub: Hub, fake: FakeDriver) -> None:
    await approve(hub)
    with pytest.raises(HubError, match="risky"):
        await hub.act("projector", "power", "off")
    assert fake.world[FAKE_ID].on is True
    await hub.act("projector", "power", "off", {"confirm": True})
    assert fake.world[FAKE_ID].on is False


async def test_follows_a_device_to_its_new_address(hub: Hub, fake: FakeDriver) -> None:
    await approve(hub)
    fake.world[FAKE_ID].address = "10.0.0.99"  # DHCP handed out a new lease
    await hub.act("projector", "media", "play")
    device = hub.registry.get(FAKE_ID)
    assert device is not None and device.address == "10.0.0.99"
    assert device.approved and device.name == "projector"  # identity survived the move


async def test_unreachable_device_gives_a_human_reason(hub: Hub, fake: FakeDriver) -> None:
    await approve(hub)
    fake.world[FAKE_ID].online = False
    with pytest.raises(HubError, match="projector is not reachable on the network"):
        await hub.act("projector", "media", "play")
    (entry,) = await hub.devices()
    assert entry["reachable"] is False


async def test_health_check_backs_off_and_recovers(hub: Hub, fake: FakeDriver) -> None:
    await approve(hub)
    fake.world[FAKE_ID].online = False
    runtime = hub._rt(hub.registry.all()[0])
    delays = []
    for _ in range(3):
        runtime.next_check = 0  # pretend the back-off elapsed
        before = runtime.failures
        await hub.check_health()
        assert runtime.failures == before + 1
        delays.append(hub.health_interval * 2 ** (runtime.failures - 1))
    assert delays == [10, 20, 40] and runtime.reachable is False
    await hub.check_health()  # not due yet: skipped
    assert runtime.failures == 3
    fake.world[FAKE_ID].online = True
    runtime.next_check = 0
    await hub.check_health()
    assert runtime.reachable is True and runtime.failures == 0


async def test_backoff_is_capped(hub: Hub, fake: FakeDriver) -> None:
    await approve(hub)
    fake.world[FAKE_ID].online = False
    device = hub.registry.all()[0]
    hub._rt(device).failures = 30
    hub._mark(device, ok=False)
    import time

    assert hub._rt(device).next_check - time.monotonic() <= hub.max_backoff


async def test_run_guard(hub: Hub, fake: FakeDriver) -> None:
    await approve(hub)
    result = await hub.run("projector", "getprop ro.product.model")
    assert result["stdout"] == "ran getprop ro.product.model\n" and result["exit_code"] == 0
    with pytest.raises(HubError, match="confirm=true"):
        await hub.run("projector", "rm -rf /")
    assert "run:rm -rf /" not in fake.world[FAKE_ID].log
    await hub.run("projector", "rm -rf /", confirm=True)
    assert "run:rm -rf /" in fake.world[FAKE_ID].log


async def test_strict_devices_need_a_yes_for_every_raw_command(hub: Hub, fake: FakeDriver) -> None:
    await approve(hub)
    device = hub.registry.resolve("projector")
    device.strict = True
    hub.registry.upsert(device)
    assert (await hub.devices())[0]["strict"] is True
    with pytest.raises(HubError, match="strict mode"):
        await hub.run("projector", "getprop ro.product.model")
    result = await hub.run("projector", "getprop ro.product.model", confirm=True)
    assert result["exit_code"] == 0


async def test_run_output_is_capped(hub: Hub) -> None:
    await approve(hub)
    result = await hub.run("projector", "x" * (OUTPUT_CAP + 50))
    assert len(result["stdout"]) == OUTPUT_CAP and result["truncated"] is True


async def test_observe_returns_a_downscaled_jpeg(hub: Hub) -> None:
    await approve(hub)
    assert Image.open(io.BytesIO(await hub.observe("projector"))).format == "JPEG"
    big = io.BytesIO()
    Image.new("RGB", (3840, 2160)).save(big, "PNG")
    assert Image.open(io.BytesIO(to_jpeg(big.getvalue()))).size == (1280, 720)


async def test_background_loop_starts_and_stops(hub: Hub) -> None:
    await hub.start()
    assert [d["id"] for d in await hub.devices()] == [FAKE_ID]  # waited for the first scan
    await hub.stop()


async def test_unknown_device(hub: Hub) -> None:
    with pytest.raises(HubError, match="No devices are known"):
        await hub.state("projector")
    await approve(hub)
    with pytest.raises(HubError, match="No device matches 'toaster'"):
        await hub.state("toaster")

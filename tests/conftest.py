from __future__ import annotations

from pathlib import Path

import pytest

from connector_hub.driver import Manifest
from connector_hub.drivers.fake.driver import FakeDevice, FakeDriver
from connector_hub.hub import Hub
from connector_hub.loader import BUILTIN_DIR
from connector_hub.registry import Registry

FAKE_ID = "fake-aabbccddeeff"


@pytest.fixture
def registry(tmp_path: Path) -> Registry:
    return Registry(tmp_path / "devices.json")


@pytest.fixture
def fake() -> FakeDriver:
    driver = FakeDriver(Manifest.load(BUILTIN_DIR / "fake" / "manifest.toml"))
    driver.world[FAKE_ID] = FakeDevice(address="10.0.0.5")
    return driver


@pytest.fixture
def hub(registry: Registry, fake: FakeDriver) -> Hub:
    return Hub(registry, {"fake": fake}, health_interval=10, rescan_cooldown=0)


async def approve(hub: Hub, name: str = "projector") -> None:
    """Scan, then approve the fake device the way the CLI does."""
    await hub.scan()
    device = hub.registry.get(FAKE_ID)
    assert device is not None
    device.approved, device.name = True, name
    hub.registry.upsert(device)

"""A complete driver in ~60 lines. Devices are plain objects in `self.world`."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

from connector_hub.driver import Device, Discovered, Driver, Manifest, RunResult, Unreachable

# A 1x1 PNG.
PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGPgEpEDAABoAD1UCKP3AAAAAElFTkSuQmCC"
)


@dataclass
class FakeDevice:
    address: str
    online: bool = True
    on: bool = True
    volume: int = 30
    playing: bool = False
    log: list[str] = field(default_factory=list)


class FakeDriver(Driver):
    def __init__(self, manifest: Manifest) -> None:
        super().__init__(manifest)
        self.world: dict[str, FakeDevice] = {}  # device id -> simulated device

    def _get(self, device: Device) -> FakeDevice:
        fake = self.world.get(device.id)
        if fake is None or not fake.online or fake.address != device.address:
            raise Unreachable(f"nothing answers at {device.address}")
        return fake

    async def discover(self, known: list[Device]) -> list[Discovered]:
        return [
            Discovered(id=device_id, address=fake.address, name="Fake")
            for device_id, fake in self.world.items()
            if fake.online
        ]

    async def connect(self, device: Device) -> None:
        self._get(device)

    async def health(self, device: Device) -> bool:
        fake = self.world.get(device.id)
        return bool(fake and fake.online and fake.address == device.address)

    async def state(self, device: Device) -> dict[str, Any]:
        fake = self._get(device)
        status = "playing" if fake.playing else "paused"
        return {"awake": fake.on, "media": {"status": status}, "volume": {"level": fake.volume}}

    async def act(
        self, device: Device, capability: str, action: str, args: dict[str, Any]
    ) -> dict[str, Any] | None:
        fake = self._get(device)
        fake.log.append(f"{capability}.{action}")
        if capability == "power":
            fake.on = action == "on"
        elif capability == "media":
            fake.playing = action == "play"
        elif action == "set":
            fake.volume = int(args["level"])
        else:
            fake.volume += 5 if action == "up" else -5
        return {"volume": {"level": fake.volume}} if capability == "volume" else None

    async def observe(self, device: Device) -> bytes:
        self._get(device)
        return PIXEL

    async def run(self, device: Device, command: str, timeout: float) -> RunResult:
        self._get(device).log.append(f"run:{command}")
        return RunResult(stdout=f"ran {command}\n", stderr="", exit_code=0)

"""The driver contract. This is the only module a connector author needs to import."""

from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from connector_hub import vocabulary


class DriverError(Exception):
    """An operation failed. The message is shown to the agent, so write it for a human."""


class Unreachable(DriverError):
    """The device could not be reached (off, asleep, moved address). Triggers re-discovery."""


@dataclass
class Device:
    """A device in the registry. Persisted in ~/.connectors/devices.json."""

    id: str  # stable hardware identity, never an IP address
    name: str  # friendly name; set by the user on approval
    driver: str
    address: str  # last known address; may change, the hub re-discovers it
    approved: bool = False
    strict: bool = False  # personal device: every raw `run` command needs the user's yes
    capabilities: dict[str, list[str]] = field(default_factory=dict)
    info: dict[str, str] = field(default_factory=dict)  # model, os version, ...

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Device:
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)


@dataclass
class Discovered:
    """What `discover()` reports for each device it finds."""

    id: str  # stable id, conventionally "<prefix>-<hardware id>"
    address: str
    name: str = ""  # suggested friendly name
    info: dict[str, str] = field(default_factory=dict)
    capabilities: dict[str, list[str]] | None = None  # None = everything in the manifest
    strict: bool = False  # suggest strict mode (personal devices such as phones)


@dataclass
class RunResult:
    stdout: str
    stderr: str
    exit_code: int | None  # None if the command timed out
    timed_out: bool = False


@dataclass
class Manifest:
    name: str
    description: str = ""
    capabilities: dict[str, list[str]] = field(default_factory=dict)
    risky: list[str] = field(default_factory=list)  # "capability.action" needing confirmation
    enabled: bool = True

    @classmethod
    def load(cls, path: Path) -> Manifest:
        data = tomllib.loads(path.read_text())
        manifest = cls(
            name=data["name"],
            description=data.get("description", ""),
            capabilities={k: list(v) for k, v in data.get("capabilities", {}).items()},
            risky=list(data.get("risky", [])),
            enabled=bool(data.get("enabled", True)),
        )
        manifest.validate(str(path))
        return manifest

    def validate(self, where: str = "manifest") -> None:
        vocabulary.validate(self.capabilities, where)
        for item in self.risky:
            capability, _, action = item.partition(".")
            if action not in self.capabilities.get(capability, []):
                raise ValueError(f"{where}: risky action {item!r} is not a declared action")


class Driver:
    """Base class for drivers. Subclass it in `<driver folder>/driver.py`.

    Every method gets the `Device` it should talk to; `device.address` is the last
    known address. Raise `Unreachable` when the device cannot be contacted and
    `DriverError` for anything else, with a message a non-technical person can read.
    """

    def __init__(self, manifest: Manifest) -> None:
        self.manifest = manifest

    async def discover(self, known: list[Device]) -> list[Discovered]:
        """Find devices. `known` are this driver's remembered devices: probe them first."""
        raise NotImplementedError

    async def probe(self, address: str) -> Discovered | None:
        """Optional: identify the device at an address the user typed in (`connectors add`)."""
        return None

    async def connect(self, device: Device) -> None:
        """Make sure `device` is connected at `device.address` and really is that device.

        Called before every operation, so it must be cheap when already connected.
        """
        raise NotImplementedError

    async def health(self, device: Device) -> bool:
        """Cheap liveness check, called every ~25 s. Return False rather than raising."""
        raise NotImplementedError

    async def state(self, device: Device) -> dict[str, Any]:
        """Current state. Use the keys: awake, app, media {title, status}, volume {level}."""
        raise NotImplementedError

    async def act(
        self, device: Device, capability: str, action: str, args: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Perform `capability.action`. The hub has already validated both names."""
        raise NotImplementedError

    async def observe(self, device: Device) -> bytes:
        """Optional: return a screenshot as encoded image bytes (PNG or JPEG)."""
        raise DriverError(f"{self.manifest.name} devices cannot be observed")

    async def run(self, device: Device, command: str, timeout: float) -> RunResult:
        """Optional: run a raw command on the device."""
        raise DriverError(f"{self.manifest.name} devices do not support raw commands")

    async def close(self) -> None:  # noqa: B027 - optional hook
        """Optional: release resources when the hub stops."""

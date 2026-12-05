# Writing a driver

A driver teaches the hub how to talk to one family of devices. It is one folder with two
files. You never touch MCP code, the registry, retries or approval: the hub does all of that.

```
my_driver/
  manifest.toml   # what the driver can do
  driver.py       # one class that does it
  ...             # any helper modules you like (use relative imports)
```

Put the folder in `~/.connectors/drivers/` (third-party) or `src/connector_hub/drivers/`
(built-in). It is picked up the next time the hub starts. The smallest complete example is
[`drivers/fake`](../src/connector_hub/drivers/fake/driver.py); the real-world one is
[`drivers/android_adb`](../src/connector_hub/drivers/android_adb/driver.py).

## 1. The manifest

```toml
name = "ir_blaster"
description = "TVs and amplifiers controlled through a USB infrared blaster."
risky = ["power.off"]          # optional: actions that need args.confirm=true
# enabled = false              # optional: keep the driver from loading

[capabilities]
power = ["on", "off"]
volume = ["up", "down", "mute"]
navigate = ["up", "down", "left", "right", "ok", "back"]
```

Capabilities and actions must come from the shared vocabulary in
[`vocabulary.py`](../src/connector_hub/vocabulary.py). Declare only what your devices can do.
A manifest that uses a word outside the vocabulary is rejected at load time; this is what
keeps `media.pause` meaning the same thing everywhere. If you need a new word, add it to the
vocabulary in a pull request rather than inventing a private one.

## 2. The class

Subclass `connector_hub.driver.Driver` in `driver.py`. The hub instantiates it with the parsed
manifest (`self.manifest`).

```python
from typing import Any

from connector_hub.driver import Device, Discovered, Driver, DriverError, Unreachable


class IrBlaster(Driver):
    async def discover(self, known: list[Device]) -> list[Discovered]:
        """Find devices. Re-probe `known` ones first, then look for new ones."""
        return [Discovered(id="ir-<hardware id>", address="/dev/ttyUSB0", name="IR blaster")]

    async def connect(self, device: Device) -> None:
        """Called before every operation. Cheap when already connected.
        Raise Unreachable if the device is not there (or is a different device)."""

    async def health(self, device: Device) -> bool:
        """Called every ~25 s for approved devices. Return False instead of raising."""
        return True

    async def state(self, device: Device) -> dict[str, Any]:
        """Report what you can, using the shared keys (omit what you cannot know):
        awake, app {name}, media {title, status}, volume {level 0-100}."""
        return {"awake": None}

    async def act(self, device: Device, capability: str, action: str, args: dict[str, Any]):
        """Do it. The hub has already checked that capability/action are declared for this
        device, that the device is approved and connected, and that risky actions were
        confirmed. Return None or a small dict of extra result fields."""
```

Optional methods; implement them only if the device supports them:

```python
async def observe(self, device: Device) -> bytes:
    """A screenshot as PNG or JPEG bytes. The hub downsizes and re-encodes it."""


async def run(self, device: Device, command: str, timeout: float) -> RunResult:
    """Raw command escape hatch. The hub applies the destructive-command guard,
    clamps the timeout and caps the output."""


async def close(self) -> None:
    """Release resources when the hub stops."""
```

## Rules of the road

- **Identity is hardware, never an address.** `Discovered.id` must be stable across reboots
  and DHCP leases: a MAC address, a serial number, a USB serial. Prefix it (`ir-...`) so ids
  from different drivers cannot collide. `address` is whatever you need to reach the device
  again (`host:port`, a serial port path) and may change between discoveries; the hub stores
  the latest one and passes it back as `device.address`.
- **Verify identity in `connect`.** If something else now answers at `device.address`, raise
  `Unreachable`. The hub then runs discovery, finds the new address by id and retries.
- **Two exception types.** `Unreachable` = "could not reach the device" (the hub re-discovers,
  backs off and tells the user it may be powered off). `DriverError` = anything else. Write
  both messages for a person: they are read aloud by an assistant.
- **Never block the event loop.** Use asyncio subprocesses and sockets, or
  `asyncio.to_thread` for blocking libraries. Put timeouts on everything.
- **Never write to stdout.** It carries the MCP protocol. Use `logging`; give subprocesses
  `stdin=DEVNULL`.
- **Per-device capabilities.** If devices of one driver differ, return a narrower
  `capabilities` dict in `Discovered`; otherwise the manifest's set is used.
- **New devices start unapproved.** You do not need to handle that; nothing but `discover`
  (and whatever it does to identify a device) runs against a device until the user approves it.

## Testing

Keep I/O behind something you can replace. `android_adb` takes its adb runner and its port
scanner as constructor arguments, so its tests script the conversation
([`tests/test_android_adb.py`](../tests/test_android_adb.py)). To exercise your driver through
the whole hub, build one directly:

```python
hub = Hub(Registry(tmp_path / "devices.json"), {"ir_blaster": my_driver})
await hub.scan()
```

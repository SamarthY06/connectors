"""The hub: owns the registry, the drivers and all connection management.

The agent-facing tools (see server.py) are thin wrappers over the public methods here.
Every failure surfaces as a `HubError` whose message is written for a human.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import time
from dataclasses import dataclass
from typing import Any

from PIL import Image

from connector_hub import safety
from connector_hub.driver import Device, Discovered, Driver, DriverError, Unreachable
from connector_hub.registry import Registry, RegistryError

log = logging.getLogger(__name__)

OUTPUT_CAP = 20_000  # characters of stdout / stderr returned by run()
MAX_RUN_TIMEOUT = 120.0
SCREENSHOT_MAX_SIDE = 1280


class HubError(Exception):
    """A tool call failed; the message is safe to show to the agent and the user."""


@dataclass
class _Runtime:
    reachable: bool | None = None  # None = not checked yet
    failures: int = 0
    next_check: float = 0.0
    error: str = ""


def to_jpeg(image: bytes, max_side: int = SCREENSHOT_MAX_SIDE, quality: int = 80) -> bytes:
    with Image.open(io.BytesIO(image)) as img:
        rgb = img.convert("RGB")
        rgb.thumbnail((max_side, max_side))
        out = io.BytesIO()
        rgb.save(out, format="JPEG", quality=quality)
        return out.getvalue()


class Hub:
    def __init__(
        self,
        registry: Registry,
        drivers: dict[str, Driver],
        health_interval: float = 25.0,
        scan_interval: float = 300.0,
        max_backoff: float = 900.0,
        rescan_cooldown: float = 10.0,
    ) -> None:
        self.registry = registry
        self.drivers = drivers
        self.health_interval = health_interval
        self.scan_interval = scan_interval
        self.max_backoff = max_backoff
        self.rescan_cooldown = rescan_cooldown
        self._runtime: dict[str, _Runtime] = {}
        self._scan_task: asyncio.Task[list[dict[str, Any]]] | None = None
        self._last_scan = float("-inf")
        self._background: asyncio.Task[None] | None = None

    # ---- lifecycle -------------------------------------------------------------------

    async def start(self) -> None:
        """Start background discovery and health checking."""
        self._scan_task = asyncio.create_task(self._scan())
        self._background = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        for task in (self._background, self._scan_task):
            if task and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        for driver in self.drivers.values():
            with contextlib.suppress(Exception):
                await driver.close()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.health_interval)
            try:
                await self.check_health()
                devices = self.registry.all()
                stale = time.monotonic() - self._last_scan >= self.scan_interval
                missing = any(d.approved and not self._rt(d).reachable for d in devices)
                if stale and (missing or not devices):
                    await self.scan()
            except Exception:
                log.exception("background check failed")

    # ---- discovery -------------------------------------------------------------------

    async def scan(self) -> list[dict[str, Any]]:
        """Run discovery on every driver. Concurrent callers share one scan."""
        if self._scan_task is None or self._scan_task.done():
            self._scan_task = asyncio.create_task(self._scan())
        return await asyncio.shield(self._scan_task)

    async def _scan(self) -> list[dict[str, Any]]:
        async def one(driver: Driver) -> list[dict[str, Any]]:
            name = driver.manifest.name
            known = [d for d in self.registry.all() if d.driver == name]
            try:
                found = await driver.discover(known)
            except Exception as exc:
                log.warning("discovery failed for driver %s: %s", name, exc)
                return []
            return [self._merge(driver, item) for item in found]

        try:
            results = await asyncio.gather(*(one(d) for d in self.drivers.values()))
        finally:
            self._last_scan = time.monotonic()
        return [item for group in results for item in group]

    def _merge(self, driver: Driver, found: Discovered) -> dict[str, Any]:
        capabilities = found.capabilities or driver.manifest.capabilities
        device = self.registry.get(found.id)
        is_new = device is None
        if device is None:
            device = Device(
                id=found.id,
                name=self._unique_name(found.name or driver.manifest.name),
                driver=driver.manifest.name,
                address=found.address,
                capabilities=capabilities,
                info=found.info,
                strict=found.strict,
            )
            log.info("discovered new device %s (%s) — awaiting approval", device.id, device.name)
            self.registry.upsert(device)
        elif (device.address, device.capabilities, device.info) != (
            found.address,
            capabilities,
            found.info,
        ):
            if device.address != found.address:
                log.info("%s moved from %s to %s", device.name, device.address, found.address)
            device.address, device.capabilities, device.info = (
                found.address,
                capabilities,
                found.info,
            )
            self.registry.upsert(device)
        self._mark(device, ok=True)
        return {"id": device.id, "name": device.name, "new": is_new, "approved": device.approved}

    async def add(self, address: str) -> dict[str, Any] | None:
        """Register the device at an address the user gave (for devices discovery cannot see)."""
        for driver in self.drivers.values():
            found = await driver.probe(address)
            if found is not None:
                return self._merge(driver, found)
        return None

    def _unique_name(self, base: str) -> str:
        taken = {d.name.lower() for d in self.registry.all()}
        name, n = base, 1
        while name.lower() in taken:
            n += 1
            name = f"{base} {n}"
        return name

    # ---- connection management -------------------------------------------------------

    def _rt(self, device: Device) -> _Runtime:
        return self._runtime.setdefault(device.id, _Runtime())

    def _mark(self, device: Device, ok: bool, error: str = "") -> None:
        rt = self._rt(device)
        rt.reachable, rt.error = ok, error
        if ok:
            rt.failures, rt.next_check = 0, 0.0
        else:
            rt.failures += 1
            delay = min(self.health_interval * 2 ** (rt.failures - 1), self.max_backoff)
            rt.next_check = time.monotonic() + delay

    def _driver(self, device: Device) -> Driver:
        driver = self.drivers.get(device.driver)
        if driver is None:
            raise HubError(f"The '{device.driver}' driver needed for {device.name} is not loaded.")
        return driver

    async def check_health(self) -> None:
        """Health-check approved devices that are due; reconnect with exponential back-off."""
        now = time.monotonic()
        due = [
            d
            for d in self.registry.all()
            if d.approved and d.driver in self.drivers and self._rt(d).next_check <= now
        ]
        await asyncio.gather(*(self._check(d) for d in due))

    async def _check(self, device: Device) -> None:
        driver = self.drivers[device.driver]
        try:
            if not await driver.health(device):
                await driver.connect(device)
            self._mark(device, ok=True)
        except Exception as exc:
            if self._rt(device).reachable is not False:
                log.info("%s became unreachable: %s", device.name, exc)
            self._mark(device, ok=False, error=str(exc))

    async def ensure_connected(self, device: Device) -> Device:
        """Connect to `device`, re-discovering it if its address changed."""
        driver = self._driver(device)
        try:
            await driver.connect(device)
        except Unreachable as exc:
            error: DriverError = exc
            if time.monotonic() - self._last_scan >= self.rescan_cooldown:
                await self.scan()
                device = self.registry.get(device.id) or device
                try:
                    await driver.connect(device)
                except DriverError as retry_exc:
                    error = retry_exc
                else:
                    self._mark(device, ok=True)
                    return device
            self._mark(device, ok=False, error=str(error))
            raise HubError(self._unreachable(device, error)) from error
        except DriverError as exc:
            self._mark(device, ok=False, error=str(exc))
            raise HubError(str(exc)) from exc
        self._mark(device, ok=True)
        return device

    @staticmethod
    def _unreachable(device: Device, error: Exception) -> str:
        return (
            f"{device.name} is not reachable on the network — it may be powered off, "
            f"asleep or disconnected. ({error})"
        )

    def _resolve(self, query: str) -> Device:
        """Resolve a device reference and check that the user approved the device."""
        try:
            device = self.registry.resolve(query)
        except RegistryError as exc:
            raise HubError(str(exc)) from exc
        if not device.approved:
            raise HubError(
                f"{device.name} ({device.id}) was discovered but is not approved yet. Ask the "
                f"user to run: connectors approve {device.id} --name <friendly name>"
            )
        return device

    async def _use(self, query: str) -> tuple[Device, Driver]:
        device = await self.ensure_connected(self._resolve(query))
        return device, self._driver(device)

    @contextlib.asynccontextmanager
    async def _errors(self, device: Device) -> Any:
        try:
            yield
        except Unreachable as exc:
            self._mark(device, ok=False, error=str(exc))
            raise HubError(self._unreachable(device, exc)) from exc
        except DriverError as exc:
            raise HubError(str(exc)) from exc
        except NotImplementedError as exc:
            raise HubError(f"The {device.driver} driver does not support this.") from exc

    # ---- the tool surface ------------------------------------------------------------

    async def devices(self) -> list[dict[str, Any]]:
        if self._scan_task and not self._scan_task.done():  # first scan still running
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(self._scan_task), timeout=20)
        out = []
        for device in self.registry.all():
            driver = self.drivers.get(device.driver)
            entry: dict[str, Any] = {
                "id": device.id,
                "name": device.name,
                "driver": device.driver,
                "reachable": bool(self._rt(device).reachable),
                "approved": device.approved,
                "strict": device.strict,
                "capabilities": device.capabilities,
                "info": device.info,
            }
            if driver:
                entry["risky_actions"] = driver.manifest.risky
                entry["can_observe"] = type(driver).observe is not Driver.observe
                entry["can_run"] = type(driver).run is not Driver.run
            if not device.approved:
                entry["note"] = (
                    "Not approved; unusable until the user runs: "
                    f"connectors approve {device.id} --name <friendly name>"
                )
            out.append(entry)
        return out

    async def state(self, query: str) -> dict[str, Any]:
        device, driver = await self._use(query)
        async with self._errors(device):
            state = await driver.state(device)
        return {"device": device.name, "reachable": True, **state}

    async def act(
        self, query: str, capability: str, action: str, args: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        args = dict(args or {})
        device = self._resolve(query)
        actions = device.capabilities.get(capability)
        if actions is None:
            raise HubError(
                f"{device.name} has no '{capability}' capability. "
                f"It supports: {', '.join(device.capabilities)}."
            )
        if action not in actions:
            raise HubError(
                f"'{action}' is not a {capability} action on {device.name}. "
                f"Valid: {', '.join(actions)}."
            )
        driver = self._driver(device)
        if f"{capability}.{action}" in driver.manifest.risky and not args.pop("confirm", False):
            raise HubError(
                f"{capability}.{action} on {device.name} is marked risky. Get the user's "
                "explicit yes, then repeat with args.confirm=true."
            )
        args.pop("confirm", None)
        device = await self.ensure_connected(device)
        async with self._errors(device):
            result = await driver.act(device, capability, action, args)
        return {
            "ok": True,
            "device": device.name,
            "did": f"{capability}.{action}",
            **(result or {}),
        }

    async def observe(self, query: str) -> bytes:
        """Screenshot of the device as JPEG bytes, downscaled."""
        device, driver = await self._use(query)
        async with self._errors(device):
            image = await driver.observe(device)
        try:
            return await asyncio.to_thread(to_jpeg, image)
        except Exception as exc:
            raise HubError(f"{device.name} returned an unreadable screenshot ({exc}).") from exc

    async def run(
        self, query: str, command: str, confirm: bool = False, timeout: float = 20.0
    ) -> dict[str, Any]:
        reason = safety.check_command(command)
        if reason and not confirm:
            raise HubError(
                f"Refused: this command looks destructive ({reason}). Ask the user out loud, "
                "and only if they say yes repeat the call with confirm=true."
            )
        if self._resolve(query).strict and not confirm:
            raise HubError(
                "Refused: this is a personal device in strict mode, so every raw command needs "
                "the user's yes. Tell them exactly what the command does, and only if they say "
                "yes repeat the call with confirm=true."
            )
        device, driver = await self._use(query)
        timeout = max(1.0, min(float(timeout), MAX_RUN_TIMEOUT))
        async with self._errors(device):
            result = await driver.run(device, command, timeout)
        return {
            "device": device.name,
            "stdout": result.stdout[:OUTPUT_CAP],
            "stderr": result.stderr[:OUTPUT_CAP],
            "exit_code": result.exit_code,
            "timed_out": result.timed_out,
            "truncated": len(result.stdout) > OUTPUT_CAP or len(result.stderr) > OUTPUT_CAP,
        }

    async def rescan(self) -> dict[str, Any]:
        found = await self.scan()
        return {"found": found, "devices": await self.devices()}

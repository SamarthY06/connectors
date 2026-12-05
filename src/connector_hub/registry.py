"""Persistent device registry (~/.connectors/devices.json), keyed by stable device id."""

from __future__ import annotations

import contextlib
import difflib
import json
import os
import re
import tempfile
from pathlib import Path

from connector_hub.driver import Device


class RegistryError(Exception):
    pass


def _norm(text: str) -> str:
    text = re.sub(r"^(the|my|our)\s+", "", text.strip().lower())
    return re.sub(r"[\s_]+", " ", text)


class Registry:
    """Safe to share between the server and the CLI: reloads when the file changes on disk."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._devices: dict[str, Device] = {}
        self._mtime: float | None = None
        self.refresh()

    def refresh(self) -> None:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            if self._mtime is not None:
                self._devices, self._mtime = {}, None
            return
        if mtime == self._mtime:
            return
        data = json.loads(self.path.read_text() or "{}")
        self._devices = {d["id"]: Device.from_dict(d) for d in data.get("devices", [])}
        self._mtime = mtime

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            self.path.parent.chmod(0o700)  # device ids and addresses are private
        payload = {"version": 1, "devices": [d.to_dict() for d in self._devices.values()]}
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".devices-", suffix=".json")
        with os.fdopen(fd, "w") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(tmp, self.path)
        self._mtime = self.path.stat().st_mtime

    def all(self) -> list[Device]:
        self.refresh()
        return list(self._devices.values())

    def get(self, device_id: str) -> Device | None:
        self.refresh()
        return self._devices.get(device_id)

    def upsert(self, device: Device) -> None:
        self.refresh()
        self._devices[device.id] = device
        self.save()

    def remove(self, device_id: str) -> None:
        self.refresh()
        self._devices.pop(device_id, None)
        self.save()

    def resolve(self, query: str) -> Device:
        """Find a device by id or friendly name: exact, then substring, then fuzzy."""
        devices = self.all()
        if not devices:
            raise RegistryError("No devices are known yet. Run a scan first.")
        wanted = _norm(query)
        names = ", ".join(sorted(d.name for d in devices))

        def keys(device: Device) -> list[str]:
            return [_norm(device.id), _norm(device.name)]

        exact = [d for d in devices if wanted in keys(d)]
        partial = [
            d
            for d in devices
            if wanted and any(k and (wanted in k or k in wanted) for k in keys(d))
        ]
        fuzzy = [d for d in devices if difflib.get_close_matches(wanted, keys(d), n=1, cutoff=0.7)]
        for matches in (exact, partial, fuzzy):
            # Prefer approved devices when a name is shared with an unapproved one.
            approved = [d for d in matches if d.approved]
            if len(approved) == 1 or len(matches) == 1:
                return approved[0] if len(approved) == 1 else matches[0]
            if matches:
                options = ", ".join(f"{d.name} ({d.id})" for d in matches)
                raise RegistryError(f"'{query}' matches several devices: {options}. Use the id.")
        raise RegistryError(f"No device matches '{query}'. Known devices: {names}.")

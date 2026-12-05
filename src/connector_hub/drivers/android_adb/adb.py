"""Locating and running the adb binary. The driver only talks to adb through `AdbRunner`."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from connector_hub.driver import DriverError

_FALLBACKS = [
    "/opt/homebrew/share/android-commandlinetools/platform-tools/adb",
    "~/Library/Android/sdk/platform-tools/adb",
    "~/Android/Sdk/platform-tools/adb",
]


@dataclass
class AdbResult:
    returncode: int | None  # None when the command timed out
    stdout: bytes = b""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def timed_out(self) -> bool:
        return self.returncode is None

    @property
    def text(self) -> str:
        return self.stdout.decode("utf-8", "replace")


class AdbRunner(Protocol):
    async def run(self, args: Sequence[str], timeout: float = 10.0) -> AdbResult: ...


def find_adb() -> str | None:
    """PATH, then $ANDROID_HOME / $ANDROID_SDK_ROOT, then well-known install locations."""
    if found := shutil.which("adb"):
        return found
    candidates = [
        os.path.join(os.environ[var], "platform-tools", "adb")
        for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT")
        if os.environ.get(var)
    ]
    for candidate in candidates + _FALLBACKS:
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


class Adb:
    """Runs the real adb binary."""

    def __init__(self, path: str | None = None) -> None:
        self._path = path

    @property
    def path(self) -> str:
        if self._path is None:
            self._path = find_adb()
        if self._path is None:
            raise DriverError(
                "adb was not found. Install Android platform-tools and put adb on PATH "
                "(or set ANDROID_HOME)."
            )
        return self._path

    async def run(self, args: Sequence[str], timeout: float = 10.0) -> AdbResult:
        proc = await asyncio.create_subprocess_exec(
            self.path,
            *args,
            stdin=asyncio.subprocess.DEVNULL,  # never let adb read the MCP stream
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 2)
            return AdbResult(None, b"", f"timed out after {timeout:g}s")
        return AdbResult(proc.returncode, stdout, stderr.decode("utf-8", "replace"))

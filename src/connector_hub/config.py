"""Filesystem locations and logging. All state lives in ~/.connectors (or $CONNECTORS_HOME)."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


def home() -> Path:
    return Path(os.environ.get("CONNECTORS_HOME") or Path.home() / ".connectors")


def registry_path() -> Path:
    return home() / "devices.json"


def user_drivers_dir() -> Path:
    return home() / "drivers"


def setup_logging(verbose: bool = False, to_file: bool = True) -> None:
    """Log to stderr (never stdout: that belongs to MCP) and to ~/.connectors/hub.log."""
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    stderr = logging.StreamHandler(sys.stderr)
    stderr.setFormatter(fmt)
    root.handlers = [stderr]
    if to_file:
        try:
            home().mkdir(parents=True, exist_ok=True)
            file = RotatingFileHandler(home() / "hub.log", maxBytes=1_000_000, backupCount=2)
            file.setFormatter(fmt)
            root.addHandler(file)
        except OSError as exc:  # read-only home etc.; stderr logging still works
            root.warning("file logging disabled: %s", exc)

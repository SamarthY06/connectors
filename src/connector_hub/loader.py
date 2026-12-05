"""Driver auto-discovery: every folder with a manifest.toml and a driver.py is a driver."""

from __future__ import annotations

import importlib
import inspect
import logging
import sys
import types
from pathlib import Path

from connector_hub import config
from connector_hub.driver import Driver, Manifest

log = logging.getLogger(__name__)

BUILTIN_DIR = Path(__file__).parent / "drivers"
_EXTERNAL_PACKAGE = "connector_hub_external"


def _driver_class(module: types.ModuleType) -> type[Driver]:
    for _, obj in inspect.getmembers(module, inspect.isclass):
        if issubclass(obj, Driver) and obj is not Driver and obj.__module__ == module.__name__:
            return obj
    raise ImportError(f"{module.__name__} defines no Driver subclass")


def load_driver(folder: Path, builtin: bool) -> Driver:
    manifest = Manifest.load(folder / "manifest.toml")
    if builtin:
        module = importlib.import_module(f"connector_hub.drivers.{folder.name}.driver")
    else:
        # Give the folder a synthetic package so its modules can use relative imports.
        package_name = f"{_EXTERNAL_PACKAGE}.{folder.name}"
        if _EXTERNAL_PACKAGE not in sys.modules:
            parent = types.ModuleType(_EXTERNAL_PACKAGE)
            parent.__path__ = []
            sys.modules[_EXTERNAL_PACKAGE] = parent
        package = types.ModuleType(package_name)
        package.__path__ = [str(folder)]
        sys.modules[package_name] = package
        module = importlib.import_module(f"{package_name}.driver")
    return _driver_class(module)(manifest)


def load_drivers(
    extra_dirs: list[Path] | None = None, include_disabled: bool = False
) -> dict[str, Driver]:
    """Load built-in drivers, then third-party ones from ~/.connectors/drivers/."""
    sources = [(BUILTIN_DIR, True)]
    dirs = [config.user_drivers_dir()] if extra_dirs is None else extra_dirs
    sources += [(d, False) for d in dirs]
    drivers: dict[str, Driver] = {}
    for base, builtin in sources:
        if not base.is_dir():
            continue
        for folder in sorted(base.iterdir()):
            if not (folder / "manifest.toml").is_file():
                continue
            try:
                driver = load_driver(folder, builtin)
            except Exception:  # one broken driver must not take the hub down
                log.exception("failed to load driver from %s", folder)
                continue
            if not driver.manifest.enabled and not include_disabled:
                continue
            if driver.manifest.name in drivers:
                log.warning(
                    "driver %s from %s shadows an earlier one", driver.manifest.name, folder
                )
            drivers[driver.manifest.name] = driver
    return drivers

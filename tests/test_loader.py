from __future__ import annotations

from pathlib import Path

import pytest

from connector_hub.driver import Device, Manifest
from connector_hub.loader import load_drivers

DRIVER = """
from connector_hub.driver import Discovered, Driver
from .helper import ADDRESS


class Blaster(Driver):
    async def discover(self, known):
        return [Discovered(id="ir-1", address=ADDRESS, name="IR blaster")]
"""


def test_builtin_drivers_load_and_fake_is_opt_in() -> None:
    assert set(load_drivers(extra_dirs=[])) == {"android_adb"}
    assert set(load_drivers(extra_dirs=[], include_disabled=True)) == {"android_adb", "fake"}


async def test_third_party_driver_is_a_drop_in_folder(tmp_path: Path) -> None:
    folder = tmp_path / "ir_blaster"
    folder.mkdir()
    (folder / "manifest.toml").write_text(
        'name = "ir_blaster"\n[capabilities]\npower = ["on", "off"]\n'
    )
    (folder / "helper.py").write_text('ADDRESS = "serial:/dev/ttyUSB0"\n')
    (folder / "driver.py").write_text(DRIVER)
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "manifest.toml").write_text("name = ")  # must not break the others

    drivers = load_drivers(extra_dirs=[tmp_path])
    assert set(drivers) == {"android_adb", "ir_blaster"}
    blaster = drivers["ir_blaster"]
    assert blaster.manifest.capabilities == {"power": ["on", "off"]}
    known: list[Device] = []
    assert (await blaster.discover(known))[0].address == "serial:/dev/ttyUSB0"


def test_manifest_must_stay_inside_the_vocabulary(tmp_path: Path) -> None:
    path = tmp_path / "manifest.toml"
    path.write_text('name = "x"\n[capabilities]\nlasers = ["fire"]\n')
    with pytest.raises(ValueError, match="unknown capability 'lasers'"):
        Manifest.load(path)
    path.write_text('name = "x"\n[capabilities]\npower = ["explode"]\n')
    with pytest.raises(ValueError, match="unknown action power.explode"):
        Manifest.load(path)
    path.write_text('name = "x"\nrisky = ["power.off"]\n[capabilities]\npower = ["on"]\n')
    with pytest.raises(ValueError, match="risky action"):
        Manifest.load(path)

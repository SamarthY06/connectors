from __future__ import annotations

from pathlib import Path

import pytest

from connector_hub import config
from connector_hub.cli import main
from connector_hub.driver import Device
from connector_hub.registry import Registry


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Registry:
    monkeypatch.setenv("CONNECTORS_HOME", str(tmp_path))
    registry = Registry(config.registry_path())
    registry.upsert(Device(id="fake-aabbcc", name="Fake", driver="fake", address="10.0.0.5"))
    return registry


def test_approve_list_forget(registry: Registry, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["list"]) == 0
    assert "NOT APPROVED" in capsys.readouterr().out

    assert main(["approve", "fake-aabbcc", "--name", "projector"]) == 0
    device = registry.get("fake-aabbcc")
    assert device is not None and device.approved and device.name == "projector"

    assert main(["forget", "projector"]) == 0
    assert registry.all() == []


def test_approve_unknown_device_fails_cleanly(
    registry: Registry, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["approve", "nope-123", "--name", "tv"]) == 1
    assert "No device matches" in capsys.readouterr().err

from __future__ import annotations

from pathlib import Path

import pytest

from connector_hub.driver import Device
from connector_hub.registry import Registry, RegistryError


def make(registry: Registry, device_id: str, name: str, approved: bool = True) -> Device:
    device = Device(id=device_id, name=name, driver="fake", address="10.0.0.1", approved=approved)
    registry.upsert(device)
    return device


def test_persists_and_reloads(tmp_path: Path) -> None:
    path = tmp_path / "devices.json"
    make(Registry(path), "fake-1", "projector")
    loaded = Registry(path).get("fake-1")
    assert loaded is not None and loaded.name == "projector" and loaded.approved


def test_sees_changes_made_by_another_process(tmp_path: Path) -> None:
    path = tmp_path / "devices.json"
    server, cli = Registry(path), Registry(path)
    make(server, "fake-1", "Fake", approved=False)
    device = cli.resolve("fake-1")
    device.approved, device.name = True, "projector"
    cli.upsert(device)
    assert server.resolve("projector").approved


@pytest.mark.parametrize(
    "query", ["projector", "Projector", "the projector", "fake-1", "projecter", "proj", "FAKE-1"]
)
def test_resolve_is_forgiving(registry: Registry, query: str) -> None:
    make(registry, "fake-1", "projector")
    make(registry, "fake-2", "bedroom tv")
    assert registry.resolve(query).id == "fake-1"


def test_resolve_reports_ambiguity_and_misses(registry: Registry) -> None:
    make(registry, "fake-1", "bedroom tv")
    make(registry, "fake-2", "kitchen tv")
    with pytest.raises(RegistryError, match="several"):
        registry.resolve("tv")
    with pytest.raises(RegistryError, match="Known devices: bedroom tv, kitchen tv"):
        registry.resolve("toaster")


def test_resolve_prefers_the_approved_device(registry: Registry) -> None:
    make(registry, "fake-1", "projector")
    make(registry, "fake-2", "Projector 2", approved=False)
    assert registry.resolve("projector").id == "fake-1"


def test_remove(registry: Registry) -> None:
    make(registry, "fake-1", "projector")
    registry.remove("fake-1")
    assert registry.all() == []

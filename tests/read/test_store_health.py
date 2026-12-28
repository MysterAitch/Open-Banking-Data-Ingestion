"""Whether the store can be used, which is what the container's health check asks.

For a day and a half from 2026-12-27 every page that opens the store failed on a full volume
while the health check answered "ok".
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from obdi.ingest.store import Store
from obdi.read.store_health import MIN_FREE_BYTES, store_fault


@pytest.fixture
def store_path(tmp_path: Path) -> Path:
    path = tmp_path / "store.sqlite3"
    with Store(path):
        pass
    return path


def _free(monkeypatch: pytest.MonkeyPatch, free: int) -> None:
    usage = type("Usage", (), {"total": 98 * 2**30, "used": 93 * 2**30, "free": free})()
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage)


def test_Store_WhenReadableWithRoom_HasNoFault(store_path):
    assert store_fault(store_path) == ""


def test_Store_OnAVolumeWithNoRoomLeftForObdi_IsAFaultThoughRootStillHasSome(
    store_path, monkeypatch
):
    _free(monkeypatch, 0)

    assert store_fault(store_path) == "the data volume has no room left to write"


def test_Store_WithJustEnoughRoom_HasNoFault(store_path, monkeypatch):
    _free(monkeypatch, MIN_FREE_BYTES)

    assert store_fault(store_path) == ""


def test_Store_WhenMissing_IsAFaultAndIsNotCreatedByAsking(tmp_path):
    path = tmp_path / "store.sqlite3"

    assert store_fault(path) == "there is no store to read"
    assert not path.exists()


def test_Store_WhileAnotherProcessHoldsItLocked_HasNoFault(tmp_path):
    # Without write-ahead logging a writer's exclusive lock refuses readers: busy is not broken.
    path = tmp_path / "store.sqlite3"
    writer = sqlite3.connect(path)
    try:
        writer.execute("CREATE TABLE held (id INTEGER)")
        writer.commit()
        writer.execute("BEGIN EXCLUSIVE")

        assert store_fault(path) == ""
    finally:
        writer.close()

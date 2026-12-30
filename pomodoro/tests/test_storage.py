"""Unit tests for JSON persistence, atomic writes, platform paths, and instance lock."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from pomodoro import core
from pomodoro.config import CORRUPT_STATE_FILENAME, MSG_STORAGE_CORRUPT, MSG_STORAGE_UNAVAILABLE
from pomodoro.storage import (
    InstanceLock,
    JsonFileStorage,
    MemoryStorage,
    StorageError,
    _is_pid_alive,
    get_state_path,
    get_storage_dir,
)


def test_json_storage_round_trip_and_no_leftover_temp_files(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "state.json"
    storage = JsonFileStorage(path)
    assert storage.load() is None

    payload = core.to_dict(core.create_state())
    storage.save(payload)

    assert path.exists()
    assert storage.load() == payload
    # Only state.json should exist in the directory (no .tmp files left behind)
    assert [p.name for p in path.parent.iterdir()] == ["state.json"]


def test_corrupt_json_renamed_to_corrupt_and_returns_none(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text("{not valid json", encoding="utf-8")

    storage = JsonFileStorage(path)
    assert storage.load() is None
    assert storage.last_notice == MSG_STORAGE_CORRUPT
    assert not path.exists()
    assert (tmp_path / CORRUPT_STATE_FILENAME).read_text(encoding="utf-8") == "{not valid json"

    # Non-dict valid JSON is also quarantined
    path.write_text("[1, 2, 3]", encoding="utf-8")
    assert storage.load() is None
    assert storage.last_notice == MSG_STORAGE_CORRUPT
    assert (tmp_path / CORRUPT_STATE_FILENAME).read_text(encoding="utf-8") == "[1, 2, 3]"


def test_unwritable_folder_raises_storage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Point state path inside a regular file so mkdir fails portably even under root
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("file", encoding="utf-8")
    storage = JsonFileStorage(blocker / "state.json")

    with pytest.raises(StorageError):
        storage.save(core.to_dict(core.create_state()))
    assert storage.last_notice == MSG_STORAGE_UNAVAILABLE

    # Also test os.replace failure cleans up temp file
    valid_path = tmp_path / "ok" / "state.json"
    storage2 = JsonFileStorage(valid_path)

    def fail_replace(src: object, dst: object) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(StorageError):
        storage2.save(core.to_dict(core.create_state()))
    assert [p.name for p in valid_path.parent.iterdir()] == []


def test_platform_path_selection() -> None:
    home = Path("/Users/tester")

    win = get_storage_dir(platform="win32", env={"APPDATA": "C:/AppData"}, home=home)
    assert win == Path("C:/AppData/pomodoro")

    win_fallback = get_storage_dir(platform="win32", env={}, home=home)
    assert win_fallback == home / "AppData" / "Roaming" / "pomodoro"

    mac = get_storage_dir(platform="darwin", env={}, home=home)
    assert mac == home / "Library" / "Application Support" / "pomodoro"

    linux_xdg = get_storage_dir(platform="linux", env={"XDG_CONFIG_HOME": "/custom/cfg"}, home=home)
    assert linux_xdg == Path("/custom/cfg/pomodoro")

    linux_default = get_storage_dir(platform="linux", env={}, home=home)
    assert linux_default == home / ".config" / "pomodoro"

    state_file = get_state_path(platform="linux", env={}, home=home)
    assert state_file == home / ".config" / "pomodoro" / "state.json"


def test_memory_storage() -> None:
    mem = MemoryStorage()
    assert mem.load() is None
    data = core.to_dict(core.create_state())
    mem.save(data)
    assert mem.load() == data


def test_instance_lock_prevents_second_instance_and_clears_stale_lock(tmp_path: Path) -> None:
    lock1 = InstanceLock(tmp_path)
    lock2 = InstanceLock(tmp_path)

    assert lock1.acquire() is True
    # Same live PID in lock file rejects second instance
    assert lock2.acquire() is False

    lock1.release()
    assert lock2.acquire() is True
    lock2.release()

    # Stale lock with nonexistent PID or garbage content is automatically cleared
    lock_file = tmp_path / "state.lock"
    lock_file.write_text("99999999", encoding="ascii")
    lock3 = InstanceLock(tmp_path)
    assert lock3.acquire() is True
    lock3.release()

    lock_file.write_text("corrupt-pid", encoding="ascii")
    assert lock3.acquire() is True
    lock3.release()

    # Releasing an unacquired lock or a lock whose file was already removed is safe
    unacquired = InstanceLock(tmp_path)
    unacquired.release()

    assert lock3.acquire() is True
    lock_file.unlink()
    lock3.release()

    # If directory cannot be created, lock degrades gracefully
    blocker = tmp_path / "blocker_file"
    blocker.write_text("x", encoding="utf-8")
    assert InstanceLock(blocker / "subdir").acquire() is True


def test_is_pid_alive_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _is_pid_alive(0) is False
    assert _is_pid_alive(-1) is False
    assert _is_pid_alive(os.getpid()) is True

    def raise_perm(pid: int, sig: int) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(os, "kill", raise_perm)
    assert _is_pid_alive(12345) is True

    def raise_oserror(pid: int, sig: int) -> None:
        raise OSError("unexpected")

    monkeypatch.setattr(os, "kill", raise_oserror)
    assert _is_pid_alive(12345) is False

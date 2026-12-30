"""JSON state persistence, atomic writes, platform directories, and instance lock."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pomodoro.config import (
    APP_NAME,
    CORRUPT_STATE_FILENAME,
    LOCK_FILENAME,
    MSG_STORAGE_CORRUPT,
    MSG_STORAGE_UNAVAILABLE,
    STATE_FILENAME,
)


class StorageError(Exception):
    """Raised when persistent storage cannot be read or written."""


def get_storage_dir(
    *,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Return the platform-appropriate configuration directory for Pomodoro."""
    plat = platform if platform is not None else sys.platform
    environ = env if env is not None else os.environ
    user_home = home if home is not None else Path.home()

    if plat == "win32":
        appdata = environ.get("APPDATA", "").strip()
        base = Path(appdata) if appdata else user_home / "AppData" / "Roaming"
        return base / APP_NAME

    if plat == "darwin":
        return user_home / "Library" / "Application Support" / APP_NAME

    xdg = environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg else user_home / ".config"
    return base / APP_NAME


def get_state_path(
    *,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Return the platform-appropriate path to ``state.json``."""
    return get_storage_dir(platform=platform, env=env, home=home) / STATE_FILENAME


class JsonFileStorage:
    """Atomic JSON storage backed by ``state.json``."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.last_notice: str | None = None

    def load(self) -> dict[str, Any] | None:
        """Load JSON state from disk, quarantining corrupt files."""
        self.last_notice = None
        if not self.path.exists():
            return None

        try:
            raw_text = self.path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            self._quarantine_corrupt_file()
            self.last_notice = MSG_STORAGE_CORRUPT
            return None

        if not isinstance(parsed, dict):
            self._quarantine_corrupt_file()
            self.last_notice = MSG_STORAGE_CORRUPT
            return None

        return parsed

    def save(self, state_dict: dict[str, Any]) -> None:
        """Atomically persist ``state_dict`` using flush + fsync + replace.

        Why atomic replacement:
        Writing directly to ``state.json`` risks leaving a truncated file if
        the process crashes or is killed mid-write. Writing to a sibling temp
        file in the same directory and calling ``os.replace`` guarantees the
        destination is always either the previous valid file or the new one.
        """
        tmp_path: Path | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                json.dump(state_dict, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())

            os.replace(tmp_path, self.path)
            tmp_path = None
            self.last_notice = None
        except OSError as exc:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink(missing_ok=True)
            self.last_notice = MSG_STORAGE_UNAVAILABLE
            raise StorageError(str(exc)) from exc

    def _quarantine_corrupt_file(self) -> None:
        """Rename an unreadable or corrupt state file to ``state.json.corrupt``."""
        corrupt_path = self.path.with_name(CORRUPT_STATE_FILENAME)
        with contextlib.suppress(OSError):
            os.replace(self.path, corrupt_path)


class MemoryStorage:
    """In-memory storage used when ``--no-persist`` is passed."""

    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self._data: dict[str, Any] | None = dict(initial) if initial is not None else None
        self.last_notice: str | None = None

    def load(self) -> dict[str, Any] | None:
        """Return the in-memory state dictionary, if any."""
        return dict(self._data) if self._data is not None else None

    def save(self, state_dict: dict[str, Any]) -> None:
        """Store a copy of ``state_dict`` in memory."""
        self._data = dict(state_dict)


def _is_pid_alive(pid: int) -> bool:
    """Best-effort check for whether a local process ID is still running."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        process_query_limited_info = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(process_query_limited_info, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class InstanceLock:
    """Single-instance lock file using atomic ``O_CREAT | O_EXCL`` creation.

    Choice: prevent two desktop instances from overwriting each other's state
    file by checking a PID lock file in the config directory. Stale locks from
    crashed processes are cleared automatically.
    """

    def __init__(self, directory: Path, *, filename: str = LOCK_FILENAME) -> None:
        self.lock_path = directory / filename
        self._acquired = False
        self._pid = os.getpid()

    def acquire(self) -> bool:
        """Acquire the instance lock. Returns False if another live instance holds it."""
        try:
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            # Read-only config directory: let the app run with storage notice.
            return True

        for _ in range(2):
            try:
                fd = os.open(
                    self.lock_path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    0o600,
                )
                try:
                    os.write(fd, str(self._pid).encode("ascii"))
                finally:
                    os.close(fd)
                self._acquired = True
                return True
            except FileExistsError:
                if self._existing_lock_is_live():
                    return False
                try:
                    self.lock_path.unlink(missing_ok=True)
                except OSError:
                    return False
            except OSError:
                return True
        return False

    def _existing_lock_is_live(self) -> bool:
        try:
            content = self.lock_path.read_text(encoding="ascii").strip()
            pid = int(content)
        except (OSError, ValueError):
            return False
        if pid == self._pid:
            return True
        return _is_pid_alive(pid)

    def release(self) -> None:
        """Release the lock file if owned by the current process."""
        if not self._acquired:
            return
        self._acquired = False
        try:
            content = self.lock_path.read_text(encoding="ascii").strip()
            if content == str(self._pid):
                self.lock_path.unlink(missing_ok=True)
        except OSError:
            pass

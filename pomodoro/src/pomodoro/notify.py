"""Best-effort, stdlib-only desktop notifications for macOS and Linux."""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable

from pomodoro.config import MSG_NOTIFY_FAILED, NOTIFY_TIMEOUT_S

# Why pass title and body via ``argv`` instead of formatting a script string:
# String interpolation into an AppleScript snippet allows quotes, newlines, or
# backslashes in notification text to break out of the string literal and execute
# arbitrary AppleScript commands. Reading ``argv`` keeps code and data separate.
_MACOS_NOTIFY_SCRIPT = (
    "on run argv\n"
    "  display notification (item 2 of argv) with title (item 1 of argv)\n"
    "end run"
)


class SystemNotifier:
    """Send desktop notifications using ``osascript`` (macOS) or ``notify-send`` (Linux)."""

    def __init__(
        self,
        *,
        platform: str | None = None,
        which: Callable[[str], str | None] = shutil.which,
        on_notice: Callable[[str], None] | None = None,
    ) -> None:
        self._platform = platform if platform is not None else sys.platform
        self._which = which
        self._on_notice = on_notice
        self._reported_failure = False

    def notify(self, title: str, body: str) -> None:
        """Best-effort notification; swallows errors and reports failure at most once."""
        cmd = self._build_command(title, body)
        if cmd is None:
            return
        try:
            subprocess.run(
                cmd,
                check=False,
                timeout=NOTIFY_TIMEOUT_S,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            if not self._reported_failure:
                self._reported_failure = True
                if self._on_notice is not None:
                    self._on_notice(MSG_NOTIFY_FAILED)

    def _build_command(self, title: str, body: str) -> list[str] | None:
        if self._platform == "darwin":
            osascript = self._which("osascript")
            if not osascript:
                return None
            return [osascript, "-e", _MACOS_NOTIFY_SCRIPT, title, body]

        if self._platform.startswith("linux"):
            notify_send = self._which("notify-send")
            if not notify_send:
                return None
            return [notify_send, title, body]

        return None

"""CLI entry point for ``python -m pomodoro``."""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Sequence

from pomodoro.audio import SystemPlayer
from pomodoro.config import MSG_ALREADY_RUNNING, MSG_NO_DISPLAY, MSG_TK_MISSING
from pomodoro.controller import PomodoroController, Storage
from pomodoro.notify import SystemNotifier
from pomodoro.storage import (
    InstanceLock,
    JsonFileStorage,
    MemoryStorage,
    get_state_path,
    get_storage_dir,
)


class WallClock:
    """Wall-clock millisecond provider with optional ``--speed`` acceleration.

    Why wall clock instead of monotonic clock:
    Persisting ``end_time_ms`` across application restarts requires comparing
    timestamps across separate Python processes, where monotonic clocks are not
    comparable. Backward or forward wall-clock jumps are clamped safely in ``core``.
    """

    def __init__(self, speed: float = 1.0) -> None:
        self._speed = float(speed)
        self._anchor_real_ms = int(time.time() * 1000)

    def now_ms(self) -> int:
        real_now_ms = int(time.time() * 1000)
        if self._speed == 1.0:
            return real_now_ms
        elapsed = real_now_ms - self._anchor_real_ms
        return self._anchor_real_ms + int(elapsed * self._speed)


def _positive_speed(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("speed must be a positive number") from exc
    if value <= 0.0 or not (value < float("inf")):
        raise argparse.ArgumentTypeError("speed must be a finite positive number")
    return value


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command-line options for Pomodoro Clock."""
    parser = argparse.ArgumentParser(
        prog="pomodoro",
        description="Desktop Pomodoro timer using Tkinter and Python standard library.",
    )
    parser.add_argument(
        "--speed",
        type=_positive_speed,
        default=1.0,
        help="Time multiplier for developer testing (e.g., --speed 60 runs 1 min/sec).",
    )
    parser.add_argument(
        "--no-persist",
        action="store_true",
        help="Run with in-memory storage without reading or writing state.json.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Launch the Pomodoro Clock desktop UI."""
    args = parse_args(argv)

    try:
        import tkinter as tk
    except (ImportError, ModuleNotFoundError):
        print(MSG_TK_MISSING, file=sys.stderr)
        return 1

    from pomodoro.ui import PomodoroWindow, TkScheduler, enable_windows_dpi_awareness

    enable_windows_dpi_awareness()

    try:
        root = tk.Tk()
    except tk.TclError:
        print(MSG_NO_DISPLAY, file=sys.stderr)
        return 1

    lock: InstanceLock | None = None
    storage: Storage
    if args.no_persist:
        storage = MemoryStorage()
    else:
        storage_dir = get_storage_dir()
        lock = InstanceLock(storage_dir)
        if not lock.acquire():
            print(MSG_ALREADY_RUNNING, file=sys.stderr)
            root.destroy()
            return 1
        storage = JsonFileStorage(get_state_path())

    clock = WallClock(speed=args.speed)
    scheduler = TkScheduler(root)

    controller_ref: list[PomodoroController] = []

    def on_notice(msg: str) -> None:
        if controller_ref:
            controller_ref[0].report_notice(msg)

    audio = SystemPlayer(
        clock_ms=clock.now_ms,
        bell_fallback=root.bell,
        on_notice=on_notice,
    )
    notifier = SystemNotifier(on_notice=on_notice)

    controller = PomodoroController(
        clock=clock,
        audio=audio,
        notifier=notifier,
        storage=storage,
        scheduler=scheduler,
    )
    controller_ref.append(controller)

    window = PomodoroWindow(root, controller)

    try:
        root.mainloop()
    except KeyboardInterrupt:
        window.close()
    finally:
        window.close()
        if lock is not None:
            lock.release()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

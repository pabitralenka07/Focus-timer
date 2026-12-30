"""Tkinter UI smoke test (skipped automatically when no display is available)."""

from __future__ import annotations

import tkinter as tk
from typing import Any

import pytest

from pomodoro.audio import ChimeKind
from pomodoro.config import APP_TITLE, BTN_PAUSE, BTN_RESUME, BTN_START
from pomodoro.controller import PomodoroController
from pomodoro.core import Settings
from pomodoro.storage import MemoryStorage
from pomodoro.ui import PomodoroWindow, TkScheduler


class FakeClock:
    def __init__(self, initial_ms: int = 1_000) -> None:
        self.now = initial_ms

    def now_ms(self) -> int:
        return self.now


class SilentAudio:
    def play(self, kind: ChimeKind) -> None:
        pass

    def unlock(self) -> None:
        pass


class SilentNotifier:
    def notify(self, title: str, body: str) -> None:
        pass


def _create_root_or_skip() -> tk.Tk:
    try:
        root = tk.Tk()
        root.withdraw()
        return root
    except tk.TclError as exc:
        pytest.skip(f"No display available for Tk smoke test: {exc}")


def _assert_widget_state(widget: Any, expected: str) -> None:
    state_val = str(widget.cget("state"))
    assert state_val == expected


def test_ui_smoke_control_table_and_title_updates() -> None:
    root = _create_root_or_skip()
    clock = FakeClock()
    controller = PomodoroController(
        clock=clock,
        audio=SilentAudio(),
        notifier=SilentNotifier(),
        storage=MemoryStorage(),
        scheduler=TkScheduler(root),
        settings_defaults=Settings(work_min=25, break_min=5, long_break_min=10),
    )
    window = PomodoroWindow(root, controller)
    root.update_idletasks()

    try:
        # IDLE state checks
        assert window.toggle_btn.cget("text") == BTN_START
        _assert_widget_state(window.toggle_btn, "normal")
        _assert_widget_state(window.stop_btn, "disabled")
        _assert_widget_state(window.reset_btn, "normal")
        for w in window.settings_inputs:
            _assert_widget_state(w, "normal")
        assert root.title() == APP_TITLE

        # Invalid settings display inline error
        window.work_var.set("0")
        window._on_apply_settings()
        assert window._error_labels["work_min"].cget("text") != ""

        # Valid settings clear error and update timer
        window.work_var.set("15")
        window._on_apply_settings()
        assert window._error_labels["work_min"].cget("text") == ""
        assert window.time_label.cget("text") == "15:00"

        # RUNNING state checks
        controller.toggle()
        root.update_idletasks()
        assert window.toggle_btn.cget("text") == BTN_PAUSE
        _assert_widget_state(window.stop_btn, "normal")
        for w in window.settings_inputs:
            _assert_widget_state(w, "disabled")
        assert root.title() == "15:00 · Work"

        # PAUSED state checks
        clock.now += 60_000
        controller.toggle()
        root.update_idletasks()
        assert window.toggle_btn.cget("text") == BTN_RESUME
        _assert_widget_state(window.stop_btn, "normal")
        for w in window.settings_inputs:
            _assert_widget_state(w, "disabled")
        assert root.title() == "14:00 · Work"

        # Reset while paused opens inline confirmation instead of resetting immediately
        window._on_reset_clicked()
        assert window._reset_confirm_visible is True
        window._confirm_reset()
        assert window._reset_confirm_visible is False
        assert root.title() == APP_TITLE
        assert window.time_label.cget("text") == "15:00"

        # Stop from running returns to IDLE
        controller.toggle()
        controller.stop()
        assert window.toggle_btn.cget("text") == BTN_START
        _assert_widget_state(window.stop_btn, "disabled")
    finally:
        window.close()

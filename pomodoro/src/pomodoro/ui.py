"""Thin Tkinter + ttk view for Pomodoro Clock.

All state transitions live in ``core`` and ``controller``; this module only
renders ``ControllerSnapshot`` objects and forwards user gestures.
"""

from __future__ import annotations

import contextlib
import ctypes
import sys
import tkinter as tk
from collections.abc import Callable
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any

from pomodoro import core
from pomodoro.config import (
    APP_TITLE,
    BTN_APPLY,
    BTN_CANCEL,
    BTN_CONFIRM_RESET,
    BTN_PAUSE,
    BTN_RESET,
    BTN_RESUME,
    BTN_START,
    BTN_STOP,
    BTN_TEST_SOUND,
    CYCLE_DOT_GAP,
    CYCLE_DOT_RADIUS,
    ERROR_BG,
    ERROR_COLOR,
    FONT_TIMER_FAMILY,
    FONT_TIMER_SIZE,
    HELPER_BREAK_RANGE,
    HELPER_LONG_BREAK_RANGE,
    HELPER_WORK_RANGE,
    LABEL_AUTO_START,
    LABEL_BREAK_MIN,
    LABEL_BRING_TO_FRONT,
    LABEL_CYCLE_PREFIX,
    LABEL_DESKTOP_NOTIFY,
    LABEL_LONG_BREAK_MIN,
    LABEL_MUTE,
    LABEL_SETTINGS_TITLE,
    LABEL_VOLUME,
    LABEL_WORK_MIN,
    LONG_BREAK_EVERY,
    MAX_BREAK_MIN,
    MAX_LONG_BREAK_MIN,
    MAX_WORK_MIN,
    MIN_BREAK_MIN,
    MIN_LONG_BREAK_MIN,
    MIN_WORK_MIN,
    MSG_RESET_CONFIRM,
    NOTICE_BG,
    NOTICE_FG,
    PHASE_THEMES,
    PROGRESS_BAR_HEIGHT,
    TOP_MOST_FLASH_MS,
    WINDOW_MIN_HEIGHT,
    WINDOW_MIN_WIDTH,
)
from pomodoro.controller import ControllerSnapshot, PomodoroController
from pomodoro.core import Phase, Status, TimerState


def enable_windows_dpi_awareness() -> None:
    """Enable per-monitor/system DPI awareness on Windows without failing elsewhere."""
    if sys.platform != "win32":
        return
    windll = getattr(ctypes, "windll", None)
    if windll is not None:
        with contextlib.suppress(AttributeError, OSError):
            windll.shcore.SetProcessDpiAwareness(1)


class TkScheduler:
    """``Scheduler`` port adapter backed by ``tk.Misc.after``."""

    def __init__(self, root: tk.Misc) -> None:
        self._root = root

    def after(self, ms: int, callback: Callable[[], None]) -> str:
        return self._root.after(ms, callback)

    def cancel(self, handle: Any) -> None:
        if handle is not None:
            with contextlib.suppress(tk.TclError):
                self._root.after_cancel(handle)


class PomodoroWindow:
    """Desktop Tkinter window bound to a ``PomodoroController``."""

    def __init__(self, root: tk.Tk, controller: PomodoroController) -> None:
        self.root = root
        self.controller = controller
        self._closed = False
        self._last_front_seq = controller.snapshot().bring_to_front_seq
        self._current_theme = PHASE_THEMES[Phase.WORK.value]
        self._last_snapshot = controller.snapshot()
        self._unsubscribe: Callable[[], None] | None = None
        self._reset_confirm_visible = False
        self._syncing_widgets = False

        self._configure_window()
        self._configure_styles()
        self._build_widgets()
        self._bind_events()

        self._unsubscribe = self.controller.subscribe(self._on_snapshot)

    def _configure_window(self) -> None:
        self.root.title(APP_TITLE)
        self.root.minsize(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def _configure_styles(self) -> None:
        self.style = ttk.Style(self.root)
        available = self.style.theme_names()
        for preferred in ("clam", "aqua", "vista", "default"):
            if preferred in available:
                self.style.theme_use(preferred)
                break

        self.timer_font = tkfont.Font(
            root=self.root,
            family=FONT_TIMER_FAMILY,
            size=FONT_TIMER_SIZE,
            weight="bold",
        )
        self.phase_font = tkfont.Font(root=self.root, size=14, weight="bold")
        self.body_font = tkfont.Font(root=self.root, size=10)
        self.small_font = tkfont.Font(root=self.root, size=9)

        self.style.configure("Error.TSpinbox", fieldbackground=ERROR_BG, foreground=ERROR_COLOR)
        self.style.configure("Accent.TButton", padding=(14, 8))
        self.style.configure("Control.TButton", padding=(12, 8))
        self.style.configure("Section.TLabelframe", padding=12)

    def _build_widgets(self) -> None:
        self.container = tk.Frame(self.root, padx=20, pady=16)
        self.container.grid(row=0, column=0, sticky="nsew")
        self.container.columnconfigure(0, weight=1)

        # Notice banner (hidden unless storage/audio issues occur).
        self.notice_label = tk.Label(
            self.container,
            text="",
            bg=NOTICE_BG,
            fg=NOTICE_FG,
            font=self.small_font,
            padx=10,
            pady=6,
            wraplength=420,
            justify="left",
        )

        # Card surface for the countdown display.
        self.timer_card = tk.Frame(
            self.container,
            bd=1,
            relief="solid",
            padx=20,
            pady=18,
        )
        self.timer_card.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        self.timer_card.columnconfigure(0, weight=1)

        self.phase_label = tk.Label(self.timer_card, text="", font=self.phase_font)
        self.phase_label.grid(row=0, column=0, pady=(0, 6))

        self.time_label = tk.Label(self.timer_card, text="25:00", font=self.timer_font)
        self.time_label.grid(row=1, column=0, pady=(0, 4))

        self.session_label = tk.Label(self.timer_card, text="", font=self.body_font)
        self.session_label.grid(row=2, column=0, pady=(0, 10))

        self.progress_canvas = tk.Canvas(
            self.timer_card,
            height=PROGRESS_BAR_HEIGHT,
            highlightthickness=0,
            bd=0,
        )
        self.progress_canvas.grid(row=3, column=0, sticky="ew", pady=(0, 12))
        self.progress_canvas.bind("<Configure>", lambda _e: self._draw_progress())

        # 4-dot cycle progress indicator.
        cycle_width = (CYCLE_DOT_RADIUS * 2) * LONG_BREAK_EVERY + CYCLE_DOT_GAP * (
            LONG_BREAK_EVERY - 1
        )
        cycle_height = CYCLE_DOT_RADIUS * 2 + 8
        self.cycle_label = tk.Label(
            self.timer_card,
            text=LABEL_CYCLE_PREFIX,
            font=self.small_font,
        )
        self.cycle_label.grid(row=4, column=0, pady=(0, 4))

        self.cycle_canvas = tk.Canvas(
            self.timer_card,
            width=cycle_width + 16,
            height=cycle_height,
            highlightthickness=0,
            bd=0,
        )
        self.cycle_canvas.grid(row=5, column=0, pady=(0, 8))

        self.message_label = tk.Label(
            self.timer_card,
            text="",
            font=self.body_font,
            wraplength=400,
            justify="center",
        )
        self.message_label.grid(row=6, column=0, pady=(4, 0))

        # Primary timer controls.
        self.controls_frame = tk.Frame(self.container)
        self.controls_frame.grid(row=2, column=0, pady=(0, 8))

        self.toggle_btn = ttk.Button(
            self.controls_frame,
            text=BTN_START,
            command=self.controller.toggle,
            style="Accent.TButton",
        )
        self.toggle_btn.grid(row=0, column=0, padx=6)

        self.stop_btn = ttk.Button(
            self.controls_frame,
            text=BTN_STOP,
            command=self._on_stop_clicked,
            style="Control.TButton",
        )
        self.stop_btn.grid(row=0, column=1, padx=6)

        self.reset_btn = ttk.Button(
            self.controls_frame,
            text=BTN_RESET,
            command=self._on_reset_clicked,
            style="Control.TButton",
        )
        self.reset_btn.grid(row=0, column=2, padx=6)

        # Inline reset confirmation row (shown only when a session is in progress).
        self.confirm_frame = tk.Frame(
            self.container,
            bd=1,
            relief="solid",
            padx=10,
            pady=8,
        )
        self.confirm_frame.columnconfigure(0, weight=1)
        self.confirm_label = tk.Label(
            self.confirm_frame,
            text=MSG_RESET_CONFIRM,
            font=self.small_font,
            wraplength=260,
            justify="left",
        )
        self.confirm_label.grid(row=0, column=0, sticky="w", padx=(0, 8))

        self.confirm_reset_btn = ttk.Button(
            self.confirm_frame,
            text=BTN_CONFIRM_RESET,
            command=self._confirm_reset,
        )
        self.confirm_reset_btn.grid(row=0, column=1, padx=4)

        self.cancel_reset_btn = ttk.Button(
            self.confirm_frame,
            text=BTN_CANCEL,
            command=self._hide_reset_confirm,
        )
        self.cancel_reset_btn.grid(row=0, column=2, padx=(4, 0))

        # Settings & preferences panel.
        self.settings_frame = ttk.LabelFrame(
            self.container,
            text=LABEL_SETTINGS_TITLE,
            style="Section.TLabelframe",
        )
        self.settings_frame.grid(row=4, column=0, sticky="ew", pady=(6, 0))
        self.settings_frame.columnconfigure(1, weight=1)

        snap = self.controller.snapshot()
        self.work_var = tk.StringVar(value=str(snap.state.settings.work_min))
        self.break_var = tk.StringVar(value=str(snap.state.settings.break_min))
        self.long_break_var = tk.StringVar(value=str(snap.state.settings.long_break_min))
        self.auto_start_var = tk.BooleanVar(value=snap.state.settings.auto_start)
        self.mute_var = tk.BooleanVar(value=snap.preferences.mute)
        self.volume_var = tk.DoubleVar(value=snap.preferences.volume)
        self.notify_var = tk.BooleanVar(value=snap.preferences.desktop_notifications)
        self.front_var = tk.BooleanVar(value=snap.preferences.bring_to_front)

        self._error_labels: dict[str, tk.Label] = {}
        self._spinboxes: dict[str, ttk.Spinbox] = {}

        self._add_duration_row(
            row=0,
            key="work_min",
            label=LABEL_WORK_MIN,
            helper=HELPER_WORK_RANGE,
            var=self.work_var,
            minimum=MIN_WORK_MIN,
            maximum=MAX_WORK_MIN,
        )
        self._add_duration_row(
            row=2,
            key="break_min",
            label=LABEL_BREAK_MIN,
            helper=HELPER_BREAK_RANGE,
            var=self.break_var,
            minimum=MIN_BREAK_MIN,
            maximum=MAX_BREAK_MIN,
        )
        self._add_duration_row(
            row=4,
            key="long_break_min",
            label=LABEL_LONG_BREAK_MIN,
            helper=HELPER_LONG_BREAK_RANGE,
            var=self.long_break_var,
            minimum=MIN_LONG_BREAK_MIN,
            maximum=MAX_LONG_BREAK_MIN,
        )

        self.apply_btn = ttk.Button(
            self.settings_frame,
            text=BTN_APPLY,
            command=self._on_apply_settings,
        )
        self.apply_btn.grid(row=6, column=2, sticky="e", pady=(6, 4))

        self.form_error_label = tk.Label(
            self.settings_frame,
            text="",
            fg=ERROR_COLOR,
            font=self.small_font,
            anchor="w",
        )
        self.form_error_label.grid(row=6, column=0, columnspan=2, sticky="w", pady=(6, 4))

        self.auto_start_check = ttk.Checkbutton(
            self.settings_frame,
            text=LABEL_AUTO_START,
            variable=self.auto_start_var,
            command=self._on_auto_start_toggled,
        )
        self.auto_start_check.grid(row=7, column=0, columnspan=3, sticky="w", pady=(4, 2))

        # Audio controls row.
        audio_row = ttk.Frame(self.settings_frame)
        audio_row.grid(row=8, column=0, columnspan=3, sticky="ew", pady=(6, 2))
        audio_row.columnconfigure(2, weight=1)

        self.mute_check = ttk.Checkbutton(
            audio_row,
            text=LABEL_MUTE,
            variable=self.mute_var,
            command=self._on_mute_toggled,
        )
        self.mute_check.grid(row=0, column=0, sticky="w", padx=(0, 12))

        ttk.Label(audio_row, text=LABEL_VOLUME).grid(row=0, column=1, sticky="w", padx=(0, 6))
        self.volume_scale = ttk.Scale(
            audio_row,
            from_=0.0,
            to=1.0,
            orient="horizontal",
            variable=self.volume_var,
            command=self._on_volume_changed,
        )
        self.volume_scale.grid(row=0, column=2, sticky="ew", padx=(0, 10))

        self.test_sound_btn = ttk.Button(
            audio_row,
            text=BTN_TEST_SOUND,
            command=self.controller.test_sound,
        )
        self.test_sound_btn.grid(row=0, column=3, sticky="e")

        self.notify_check = ttk.Checkbutton(
            self.settings_frame,
            text=LABEL_DESKTOP_NOTIFY,
            variable=self.notify_var,
            command=self._on_notify_toggled,
        )
        self.notify_check.grid(row=9, column=0, columnspan=3, sticky="w", pady=(4, 2))

        self.front_check = ttk.Checkbutton(
            self.settings_frame,
            text=LABEL_BRING_TO_FRONT,
            variable=self.front_var,
            command=self._on_front_toggled,
        )
        self.front_check.grid(row=10, column=0, columnspan=3, sticky="w", pady=(2, 0))

        # Expose settings input widgets for direct verification in tests.
        self.settings_inputs: tuple[ttk.Widget, ...] = (
            self._spinboxes["work_min"],
            self._spinboxes["break_min"],
            self._spinboxes["long_break_min"],
            self.apply_btn,
            self.auto_start_check,
        )

    def _add_duration_row(
        self,
        *,
        row: int,
        key: str,
        label: str,
        helper: str,
        var: tk.StringVar,
        minimum: int,
        maximum: int,
    ) -> None:
        ttk.Label(self.settings_frame, text=label).grid(
            row=row, column=0, sticky="w", padx=(0, 10), pady=2
        )
        spin = ttk.Spinbox(
            self.settings_frame,
            from_=minimum,
            to=maximum,
            textvariable=var,
            width=8,
        )
        spin.grid(row=row, column=1, sticky="w", pady=2)
        spin.bind("<Return>", lambda _e: self._on_apply_settings())
        self._spinboxes[key] = spin

        ttk.Label(self.settings_frame, text=helper, font=self.small_font).grid(
            row=row, column=2, sticky="e", padx=(8, 0)
        )

        err_lbl = tk.Label(
            self.settings_frame,
            text="",
            fg=ERROR_COLOR,
            font=self.small_font,
            anchor="w",
        )
        err_lbl.grid(row=row + 1, column=1, columnspan=2, sticky="w")
        self._error_labels[key] = err_lbl

    def _bind_events(self) -> None:
        self.root.bind("<space>", self._on_space_pressed)
        self.root.bind("<Escape>", self._on_escape_pressed)
        self.root.bind_class("TButton", "<Return>", self._on_button_return)

    def _on_button_return(self, event: tk.Event[Any]) -> str | None:
        widget = event.widget
        if isinstance(widget, ttk.Button) and str(widget.cget("state")) != "disabled":
            widget.invoke()
            return "break"
        return None

    def _on_space_pressed(self, _event: tk.Event[Any]) -> str | None:
        focused = self.root.focus_get()
        if isinstance(focused, tk.Entry | ttk.Entry | ttk.Spinbox | tk.Text):
            return None
        self.controller.toggle()
        return "break"

    def _on_escape_pressed(self, _event: tk.Event[Any]) -> None:
        # Escape never performs destructive actions; it only cancels reset confirmation.
        if self._reset_confirm_visible:
            self._hide_reset_confirm()

    def _on_stop_clicked(self) -> None:
        self._hide_reset_confirm()
        self.controller.stop()

    def _on_reset_clicked(self) -> None:
        state = self.controller.state
        in_progress = (
            state.status in (Status.RUNNING, Status.PAUSED)
            or state.completed_work > 0
            or state.completed_breaks > 0
        )
        if in_progress:
            self._show_reset_confirm()
        else:
            self.controller.reset()

    def _show_reset_confirm(self) -> None:
        self._reset_confirm_visible = True
        self.confirm_frame.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        self.cancel_reset_btn.focus_set()

    def _hide_reset_confirm(self) -> None:
        if self._reset_confirm_visible:
            self._reset_confirm_visible = False
            self.confirm_frame.grid_remove()

    def _confirm_reset(self) -> None:
        self._hide_reset_confirm()
        self.controller.reset()

    def _on_apply_settings(self) -> None:
        raw = {
            "work_min": self.work_var.get(),
            "break_min": self.break_var.get(),
            "long_break_min": self.long_break_var.get(),
            "auto_start": self.auto_start_var.get(),
        }
        result = self.controller.apply_settings(raw)
        self._render_validation_errors(result.errors)

    def _on_auto_start_toggled(self) -> None:
        if not self._syncing_widgets:
            self.controller.set_auto_start(self.auto_start_var.get())

    def _on_mute_toggled(self) -> None:
        if not self._syncing_widgets:
            self.controller.set_mute(self.mute_var.get())

    def _on_volume_changed(self, value: str) -> None:
        if not self._syncing_widgets:
            with contextlib.suppress(ValueError):
                self.controller.set_volume(float(value))

    def _on_notify_toggled(self) -> None:
        if not self._syncing_widgets:
            self.controller.set_desktop_notifications(self.notify_var.get())

    def _on_front_toggled(self) -> None:
        if not self._syncing_widgets:
            self.controller.set_bring_to_front(self.front_var.get())

    def _render_validation_errors(self, errors: dict[str, str]) -> None:
        self.form_error_label.configure(text=errors.get("_form", ""))
        for key, spin in self._spinboxes.items():
            err = errors.get(key, "")
            self._error_labels[key].configure(text=err)
            spin.configure(style="Error.TSpinbox" if err else "TSpinbox")

    def update_controls(self, state: TimerState) -> None:
        """Update button labels and enabled/disabled states strictly from ``state.status``."""
        if state.status == Status.IDLE:
            self.toggle_btn.configure(text=BTN_START, state="normal")
            self.stop_btn.configure(state="disabled")
            self.reset_btn.configure(state="normal")
            settings_state = "normal"
        elif state.status == Status.RUNNING:
            self.toggle_btn.configure(text=BTN_PAUSE, state="normal")
            self.stop_btn.configure(state="normal")
            self.reset_btn.configure(state="normal")
            settings_state = "disabled"
        else:
            self.toggle_btn.configure(text=BTN_RESUME, state="normal")
            self.stop_btn.configure(state="normal")
            self.reset_btn.configure(state="normal")
            settings_state = "disabled"

        for widget in self.settings_inputs:
            widget["state"] = settings_state

    def _on_snapshot(self, snapshot: ControllerSnapshot) -> None:
        if self._closed:
            return
        self._last_snapshot = snapshot
        state = snapshot.state
        theme = PHASE_THEMES[state.phase.value]
        self._current_theme = theme

        self._apply_theme(theme)
        self._render_header_and_timer(snapshot)
        self._draw_progress()
        self._draw_cycle_dots(state)
        self.update_controls(state)
        self._sync_inputs_from_snapshot(snapshot)
        self._update_window_title(state)

        if state.status == Status.IDLE and self._reset_confirm_visible:
            self._hide_reset_confirm()

        if snapshot.bring_to_front_seq != self._last_front_seq:
            self._last_front_seq = snapshot.bring_to_front_seq
            self._bring_window_to_front()

    def _apply_theme(self, theme: dict[str, str]) -> None:
        self.root.configure(bg=theme["bg"])
        self.container.configure(bg=theme["bg"])
        self.controls_frame.configure(bg=theme["bg"])
        self.timer_card.configure(bg=theme["surface"], highlightbackground=theme["border"])
        self.phase_label.configure(bg=theme["surface"], fg=theme["accent"])
        self.time_label.configure(bg=theme["surface"], fg=theme["text"])
        self.session_label.configure(bg=theme["surface"], fg=theme["muted"])
        self.cycle_label.configure(bg=theme["surface"], fg=theme["muted"])
        self.message_label.configure(bg=theme["surface"], fg=theme["accent"])
        self.progress_canvas.configure(bg=theme["surface"])
        self.cycle_canvas.configure(bg=theme["surface"])
        self.confirm_frame.configure(bg=NOTICE_BG)
        self.confirm_label.configure(bg=NOTICE_BG, fg=NOTICE_FG)

    def _render_header_and_timer(self, snapshot: ControllerSnapshot) -> None:
        state = snapshot.state
        self.phase_label.configure(text=core.phase_marker(state.phase))
        self.time_label.configure(text=core.format_time(state.remaining_ms))

        if state.phase == Phase.WORK:
            session_num = state.completed_work + 1
            session_text = f"Work session {session_num} · Completed: {state.completed_work}"
        else:
            session_text = (
                f"{core.phase_label(state.phase)} · Work completed: {state.completed_work}"
            )
        self.session_label.configure(text=session_text)
        self.message_label.configure(text=snapshot.message)

        if snapshot.notice:
            self.notice_label.configure(text=snapshot.notice)
            self.notice_label.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        else:
            self.notice_label.grid_remove()

    def _draw_progress(self) -> None:
        canvas = self.progress_canvas
        width = max(1, canvas.winfo_width())
        height = PROGRESS_BAR_HEIGHT
        theme = self._current_theme
        fraction = core.progress_fraction(self._last_snapshot.state)

        canvas.delete("all")
        canvas.create_rectangle(0, 2, width, height - 2, fill=theme["track"], outline="")
        fill_width = int(round(width * fraction))
        if fill_width > 0:
            canvas.create_rectangle(0, 2, fill_width, height - 2, fill=theme["accent"], outline="")

    def _draw_cycle_dots(self, state: TimerState) -> None:
        canvas = self.cycle_canvas
        theme = self._current_theme
        filled_count = core.cycle_position(state)

        canvas.delete("all")
        radius = CYCLE_DOT_RADIUS
        cy = radius + 4
        for idx in range(LONG_BREAK_EVERY):
            cx = 8 + radius + idx * (radius * 2 + CYCLE_DOT_GAP)
            is_filled = idx < filled_count
            is_long_break_slot = idx == LONG_BREAK_EVERY - 1

            fill = theme["accent"] if is_filled else theme["surface"]
            outline = theme["accent"] if (is_filled or is_long_break_slot) else theme["track"]
            outline_width = 2.5 if is_long_break_slot else 2.0
            canvas.create_oval(
                cx - radius,
                cy - radius,
                cx + radius,
                cy + radius,
                fill=fill,
                outline=outline,
                width=outline_width,
            )

    def _sync_inputs_from_snapshot(self, snapshot: ControllerSnapshot) -> None:
        self._syncing_widgets = True
        try:
            state = snapshot.state
            # Only overwrite Spinbox text when the user is not actively editing them.
            focused = self.root.focus_get()
            if focused not in self._spinboxes.values():
                self.work_var.set(str(state.settings.work_min))
                self.break_var.set(str(state.settings.break_min))
                self.long_break_var.set(str(state.settings.long_break_min))
                self._render_validation_errors({})

            self.auto_start_var.set(state.settings.auto_start)
            self.mute_var.set(snapshot.preferences.mute)
            self.volume_var.set(snapshot.preferences.volume)
            self.notify_var.set(snapshot.preferences.desktop_notifications)
            self.front_var.set(snapshot.preferences.bring_to_front)
        finally:
            self._syncing_widgets = False

    def _update_window_title(self, state: TimerState) -> None:
        if state.status in (Status.RUNNING, Status.PAUSED):
            title = f"{core.format_time(state.remaining_ms)} · {core.phase_label(state.phase)}"
        else:
            title = APP_TITLE
        self.root.title(title)

    def _bring_window_to_front(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(TOP_MOST_FLASH_MS, self._clear_topmost)
        except tk.TclError:
            pass

    def _clear_topmost(self) -> None:
        if not self._closed:
            with contextlib.suppress(tk.TclError):
                self.root.attributes("-topmost", False)

    def close(self) -> None:
        """Cancel scheduled timers, persist state, stop audio, and destroy window."""
        if self._closed:
            return
        self._closed = True
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self.controller.shutdown()
        with contextlib.suppress(tk.TclError):
            self.root.destroy()

"""Application controller orchestrating the pure core and injected ports."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from pomodoro import core
from pomodoro.audio import ChimeKind
from pomodoro.config import (
    APP_TITLE,
    DEFAULT_VOLUME,
    LATE_THRESHOLD_MS,
    MSG_AWAY,
    MSG_BREAK_COMPLETE,
    MSG_LONG_BREAK_COMPLETE,
    MSG_LONG_BREAK_STARTED,
    MSG_READY,
    MSG_SETTINGS_APPLIED,
    MSG_SETTINGS_PAUSED_DEFERRED,
    MSG_STORAGE_CORRUPT,
    MSG_STORAGE_UNAVAILABLE,
    MSG_WORK_COMPLETE,
    TICK_INTERVAL_MS,
)
from pomodoro.core import Phase, Settings, Status, TimerState, ValidationResult
from pomodoro.storage import StorageError


class Clock(Protocol):
    """Wall-clock millisecond provider."""

    def now_ms(self) -> int: ...


class Audio(Protocol):
    """Non-blocking audio output port."""

    def play(self, kind: ChimeKind) -> None: ...

    def unlock(self) -> None: ...


class Notifier(Protocol):
    """Desktop notification port."""

    def notify(self, title: str, body: str) -> None: ...


class Storage(Protocol):
    """State persistence port."""

    def load(self) -> dict[str, Any] | None: ...

    def save(self, state_dict: dict[str, Any]) -> None: ...


class Scheduler(Protocol):
    """Single-threaded UI event-loop timer scheduler port."""

    def after(self, ms: int, callback: Callable[[], None]) -> Any: ...

    def cancel(self, handle: Any) -> None: ...


@dataclass(frozen=True)
class AppPreferences:
    """Persisted audio and window behavior preferences."""

    mute: bool = False
    volume: float = DEFAULT_VOLUME
    bring_to_front: bool = False
    desktop_notifications: bool = False


@dataclass(frozen=True)
class ControllerSnapshot:
    """Immutable view model emitted to UI subscribers."""

    state: TimerState
    preferences: AppPreferences
    message: str
    notice: str | None
    bring_to_front_seq: int


def _preferences_from_dict(data: Any) -> AppPreferences:
    """Parse UI/audio preferences safely, falling back to defaults field-by-field."""
    if not isinstance(data, Mapping):
        return AppPreferences()
    raw_prefs = data.get("preferences")
    if not isinstance(raw_prefs, Mapping):
        return AppPreferences()

    mute = raw_prefs.get("mute")
    volume = raw_prefs.get("volume")
    bring_to_front = raw_prefs.get("bring_to_front")
    desktop_notifications = raw_prefs.get("desktop_notifications")

    resolved_mute = mute if isinstance(mute, bool) else False
    resolved_volume = DEFAULT_VOLUME
    if (
        isinstance(volume, int | float)
        and not isinstance(volume, bool)
        and 0.0 <= float(volume) <= 1.0
    ):
        resolved_volume = float(volume)
    resolved_front = bring_to_front if isinstance(bring_to_front, bool) else False
    resolved_notify = desktop_notifications if isinstance(desktop_notifications, bool) else False

    return AppPreferences(
        mute=resolved_mute,
        volume=resolved_volume,
        bring_to_front=resolved_front,
        desktop_notifications=resolved_notify,
    )


class PomodoroController:
    """Coordinates ``core`` state transitions with clock, audio, storage, and UI."""

    def __init__(
        self,
        clock: Clock,
        audio: Audio,
        notifier: Notifier,
        storage: Storage,
        scheduler: Scheduler,
        settings_defaults: Settings | None = None,
    ) -> None:
        self._clock = clock
        self._audio = audio
        self._notifier = notifier
        self._storage = storage
        self._scheduler = scheduler
        self._defaults = settings_defaults if settings_defaults is not None else Settings()

        self._listeners: list[Callable[[ControllerSnapshot], None]] = []
        self._tick_handle: Any = None
        self._bring_to_front_seq: int = 0
        self._notice: str | None = None
        self._message: str = MSG_READY
        self._shutdown_done: bool = False

        self._state, self._preferences = self._load_initial_state()
        self._sync_audio_preferences()
        if self._state.status == Status.RUNNING:
            self._ensure_tick_loop()

    @property
    def state(self) -> TimerState:
        """Return the current immutable ``TimerState``."""
        return self._state

    @property
    def preferences(self) -> AppPreferences:
        """Return current user preferences."""
        return self._preferences

    @property
    def message(self) -> str:
        """Return the current status banner message."""
        return self._message

    @property
    def notice(self) -> str | None:
        """Return any non-blocking system notice (storage/audio)."""
        return self._notice

    def snapshot(self) -> ControllerSnapshot:
        """Build an immutable ``ControllerSnapshot`` for rendering."""
        return ControllerSnapshot(
            state=self._state,
            preferences=self._preferences,
            message=self._message,
            notice=self._notice,
            bring_to_front_seq=self._bring_to_front_seq,
        )

    def subscribe(self, listener: Callable[[ControllerSnapshot], None]) -> Callable[[], None]:
        """Register a listener notified on every state/view-model change."""
        self._listeners.append(listener)
        listener(self.snapshot())
        return lambda: self._unsubscribe(listener)

    def _unsubscribe(self, listener: Callable[[ControllerSnapshot], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def report_notice(self, notice: str) -> None:
        """Display a non-blocking system notice without disrupting the timer."""
        if self._notice != notice:
            self._notice = notice
            self._emit()

    def toggle(self) -> None:
        """Start, pause, or resume the timer."""
        self._audio.unlock()
        now_ms = self._clock.now_ms()
        self._state = core.toggle(self._state, now_ms)
        if self._state.status == Status.RUNNING:
            self._message = MSG_READY
            self._ensure_tick_loop()
        else:
            self._cancel_tick_loop()
        self._save_state()
        self._emit()

    def stop(self) -> None:
        """Stop the active session, restore its duration, and keep cycle counters."""
        self._cancel_tick_loop()
        self._state = core.stop(self._state)
        self._message = MSG_READY
        self._save_state()
        self._emit()

    def reset(self, *, use_defaults: bool = False) -> None:
        """Reset to WORK / IDLE with counters cleared."""
        self._cancel_tick_loop()
        target_settings = self._defaults if use_defaults else self._state.settings
        self._state = core.reset(target_settings)
        self._message = MSG_READY
        self._save_state()
        self._emit()

    def apply_settings(self, raw: Mapping[str, Any]) -> ValidationResult:
        """Validate and apply duration/auto-start settings when not RUNNING."""
        result = core.validate_settings(raw, status=self._state.status)
        if not result.valid or result.settings is None:
            return result

        was_paused = self._state.status == Status.PAUSED
        self._state = core.apply_settings(self._state, result.settings)
        self._message = MSG_SETTINGS_PAUSED_DEFERRED if was_paused else MSG_SETTINGS_APPLIED
        self._save_state()
        self._emit()
        return result

    def set_auto_start(self, enabled: bool) -> None:
        """Toggle auto-start preference (persisted with settings)."""
        updated_settings = replace(self._state.settings, auto_start=bool(enabled))
        self._state = replace(self._state, settings=updated_settings)
        self._save_state()
        self._emit()

    def set_mute(self, muted: bool) -> None:
        """Toggle mute preference."""
        self._preferences = replace(self._preferences, mute=bool(muted))
        self._sync_audio_preferences()
        self._save_state()
        self._emit()

    def set_volume(self, volume: float) -> None:
        """Update playback volume in ``[0.0, 1.0]``."""
        clamped = max(0.0, min(1.0, float(volume)))
        self._preferences = replace(self._preferences, volume=clamped)
        self._sync_audio_preferences()
        self._save_state()
        self._emit()

    def set_bring_to_front(self, enabled: bool) -> None:
        """Toggle bringing the window to front on session end."""
        self._preferences = replace(self._preferences, bring_to_front=bool(enabled))
        self._save_state()
        self._emit()

    def set_desktop_notifications(self, enabled: bool) -> None:
        """Toggle desktop notifications on session end."""
        self._preferences = replace(self._preferences, desktop_notifications=bool(enabled))
        self._save_state()
        self._emit()

    def test_sound(self) -> None:
        """Play the work-end chime immediately to preview audio output."""
        self._audio.unlock()
        self._audio.play(ChimeKind.WORK_END)

    def on_tick(self) -> None:
        """Handle a scheduled tick callback while RUNNING."""
        self._tick_handle = None
        if self._shutdown_done or self._state.status != Status.RUNNING:
            return

        now_ms = self._clock.now_ms()
        result = core.tick(self._state, now_ms)
        self._state = result.state

        if result.session_ended and result.ended_phase is not None:
            self._handle_session_end(
                ended_phase=result.ended_phase,
                next_phase=result.state.phase,
                late_ms=result.late_ms,
            )
            self._save_state()

        if self._state.status == Status.RUNNING:
            self._ensure_tick_loop()
        else:
            self._cancel_tick_loop()

        self._emit()

    def shutdown(self) -> None:
        """Cancel scheduled callbacks and persist state cleanly on exit."""
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._cancel_tick_loop()
        self._save_state()
        cleanup = getattr(self._audio, "cleanup", None)
        if callable(cleanup):
            cleanup()

    def _load_initial_state(self) -> tuple[TimerState, AppPreferences]:
        now_ms = self._clock.now_ms()
        try:
            raw = self._storage.load()
        except StorageError:
            self._notice = MSG_STORAGE_UNAVAILABLE
            return core.create_state(self._defaults), AppPreferences()

        storage_notice = getattr(self._storage, "last_notice", None)
        if isinstance(storage_notice, str) and storage_notice:
            self._notice = storage_notice

        if raw is None:
            return core.create_state(self._defaults), AppPreferences()

        state, was_corrupt, ended_while_away = core.restore_from_dict(raw, now_ms)
        prefs = _preferences_from_dict(raw)

        if was_corrupt:
            self._notice = MSG_STORAGE_CORRUPT
            return core.create_state(self._defaults), AppPreferences()

        if ended_while_away:
            self._message = MSG_AWAY
            # Persist the single-phase advance so reopening again stays consistent.
            self._persist_payload(state, prefs)

        return state, prefs

    def _handle_session_end(
        self,
        *,
        ended_phase: Phase,
        next_phase: Phase,
        late_ms: int,
    ) -> None:
        if late_ms >= LATE_THRESHOLD_MS:
            # Never ring or send stale notifications after long sleep/freeze.
            self._message = MSG_AWAY
            return

        if ended_phase == Phase.WORK:
            msg = MSG_LONG_BREAK_STARTED if next_phase == Phase.LONG_BREAK else MSG_WORK_COMPLETE
            chime_kind = ChimeKind.WORK_END
        elif ended_phase == Phase.LONG_BREAK:
            msg = MSG_LONG_BREAK_COMPLETE
            chime_kind = ChimeKind.BREAK_END
        else:
            msg = MSG_BREAK_COMPLETE
            chime_kind = ChimeKind.BREAK_END

        self._message = msg
        self._audio.play(chime_kind)
        if self._preferences.desktop_notifications:
            self._notifier.notify(APP_TITLE, msg)
        if self._preferences.bring_to_front:
            self._bring_to_front_seq += 1

    def _sync_audio_preferences(self) -> None:
        set_muted = getattr(self._audio, "set_muted", None)
        if callable(set_muted):
            set_muted(self._preferences.mute)
        set_volume = getattr(self._audio, "set_volume", None)
        if callable(set_volume):
            set_volume(self._preferences.volume)

    def _ensure_tick_loop(self) -> None:
        if self._tick_handle is None and not self._shutdown_done:
            self._tick_handle = self._scheduler.after(TICK_INTERVAL_MS, self.on_tick)

    def _cancel_tick_loop(self) -> None:
        if self._tick_handle is not None:
            handle = self._tick_handle
            self._tick_handle = None
            self._scheduler.cancel(handle)

    def _save_state(self) -> None:
        self._persist_payload(self._state, self._preferences)

    def _persist_payload(self, state: TimerState, prefs: AppPreferences) -> None:
        payload = core.to_dict(state)
        payload["preferences"] = {
            "mute": prefs.mute,
            "volume": prefs.volume,
            "bring_to_front": prefs.bring_to_front,
            "desktop_notifications": prefs.desktop_notifications,
        }
        try:
            self._storage.save(payload)
        except StorageError:
            self._notice = MSG_STORAGE_UNAVAILABLE

    def _emit(self) -> None:
        snap = self.snapshot()
        for listener in list(self._listeners):
            listener(snap)

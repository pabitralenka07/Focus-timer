"""Pure Pomodoro timer state machine, validation, and serialization.

This module performs NO I/O, NO sleeping, and NO clock reads. Every function
that needs the current time accepts ``now_ms: int`` explicitly, and every
transition returns a new immutable ``TimerState`` instance.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from pomodoro.config import (
    DEFAULT_AUTO_START,
    DEFAULT_BREAK_MIN,
    DEFAULT_LONG_BREAK_MIN,
    DEFAULT_WORK_MIN,
    ERR_REQUIRED,
    ERR_TOO_LONG,
    ERR_WHOLE_NUMBER,
    LATE_THRESHOLD_MS,
    LONG_BREAK_EVERY,
    MAX_BREAK_MIN,
    MAX_DURATION_MS,
    MAX_FUTURE_END_MS,
    MAX_LONG_BREAK_MIN,
    MAX_SETTING_STR_LEN,
    MAX_WORK_MIN,
    MIN_BREAK_MIN,
    MIN_DURATION_MS,
    MIN_LONG_BREAK_MIN,
    MIN_WORK_MIN,
    MS_PER_MINUTE,
    MS_PER_SECOND,
    MSG_SETTINGS_LOCKED,
    PHASE_LABELS,
    PHASE_MARKERS,
    SCHEMA_VERSION,
    SECONDS_PER_MINUTE,
)

_SIGNED_INT_RE = re.compile(r"^[+-]?\d+$")


class Phase(StrEnum):
    """Timer session phases."""

    WORK = "work"
    BREAK = "break"
    LONG_BREAK = "long_break"


class Status(StrEnum):
    """Timer execution states."""

    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"


@dataclass(frozen=True)
class Settings:
    """User-configurable timer durations and auto-start preference."""

    work_min: int = DEFAULT_WORK_MIN
    break_min: int = DEFAULT_BREAK_MIN
    long_break_min: int = DEFAULT_LONG_BREAK_MIN
    auto_start: bool = DEFAULT_AUTO_START


@dataclass(frozen=True)
class TimerState:
    """Immutable snapshot of the Pomodoro state machine.

    Why timestamps instead of decrementing ticks:
    Timer ticks are subject to OS scheduling jitter, UI lag, and laptop sleep.
    Storing ``end_time_ms`` and deriving ``remaining_ms = end_time_ms - now_ms``
    guarantees zero drift regardless of how often ``tick`` is called.
    """

    phase: Phase
    status: Status
    duration_ms: int
    remaining_ms: int
    end_time_ms: int | None
    completed_work: int
    completed_breaks: int
    settings: Settings


@dataclass(frozen=True)
class TickResult:
    """Result of advancing the timer with a clock timestamp."""

    state: TimerState
    session_ended: bool
    ended_phase: Phase | None
    late_ms: int


@dataclass(frozen=True)
class ValidationResult:
    """Outcome of validating raw settings input from the UI or config."""

    valid: bool
    settings: Settings | None
    errors: dict[str, str]


def duration_for_phase(phase: Phase, settings: Settings) -> int:
    """Return the configured duration in milliseconds for ``phase``."""
    if phase == Phase.WORK:
        return settings.work_min * MS_PER_MINUTE
    if phase == Phase.BREAK:
        return settings.break_min * MS_PER_MINUTE
    return settings.long_break_min * MS_PER_MINUTE


def _clamp_remaining(end_time_ms: int, now_ms: int, duration_ms: int) -> int:
    """Compute remaining ms clamped to ``[0, duration_ms]``.

    Clamping the upper bound protects against backward system clock jumps.
    """
    raw = end_time_ms - now_ms
    if raw <= 0:
        return 0
    if raw >= duration_ms:
        return duration_ms
    return raw


def create_state(settings: Settings | None = None) -> TimerState:
    """Create a fresh IDLE state at the start of a work session."""
    resolved = settings if settings is not None else Settings()
    duration_ms = duration_for_phase(Phase.WORK, resolved)
    return TimerState(
        phase=Phase.WORK,
        status=Status.IDLE,
        duration_ms=duration_ms,
        remaining_ms=duration_ms,
        end_time_ms=None,
        completed_work=0,
        completed_breaks=0,
        settings=resolved,
    )


def start(state: TimerState, now_ms: int) -> TimerState:
    """Start or resume the timer from ``now_ms``."""
    if state.status == Status.RUNNING:
        return state
    return replace(
        state,
        status=Status.RUNNING,
        end_time_ms=now_ms + state.remaining_ms,
    )


def pause(state: TimerState, now_ms: int) -> TimerState:
    """Pause a running timer, freezing ``remaining_ms``."""
    if state.status != Status.RUNNING or state.end_time_ms is None:
        return state
    remaining_ms = _clamp_remaining(state.end_time_ms, now_ms, state.duration_ms)
    return replace(
        state,
        status=Status.PAUSED,
        remaining_ms=remaining_ms,
        end_time_ms=None,
    )


def toggle(state: TimerState, now_ms: int) -> TimerState:
    """Pause if running, otherwise start or resume."""
    if state.status == Status.RUNNING:
        return pause(state, now_ms)
    return start(state, now_ms)


def stop(state: TimerState) -> TimerState:
    """Stop the current session and restore its full duration, keeping counters."""
    return replace(
        state,
        status=Status.IDLE,
        remaining_ms=state.duration_ms,
        end_time_ms=None,
    )


def reset(settings: Settings | None = None) -> TimerState:
    """Reset to WORK / IDLE with all cycle counters cleared.

    When ``settings`` is ``None``, default settings are used. Callers such as the
    controller may pass ``state.settings`` to preserve user-customized durations.
    """
    return create_state(settings)


def next_phase(state: TimerState) -> TimerState:
    """Advance one phase according to the 4-work-session Pomodoro cycle rule."""
    if state.phase == Phase.WORK:
        completed_work = state.completed_work + 1
        completed_breaks = state.completed_breaks
        upcoming = Phase.LONG_BREAK if completed_work % LONG_BREAK_EVERY == 0 else Phase.BREAK
    else:
        completed_work = state.completed_work
        completed_breaks = state.completed_breaks + 1
        upcoming = Phase.WORK

    next_duration_ms = duration_for_phase(upcoming, state.settings)
    return replace(
        state,
        phase=upcoming,
        status=Status.IDLE,
        duration_ms=next_duration_ms,
        remaining_ms=next_duration_ms,
        end_time_ms=None,
        completed_work=completed_work,
        completed_breaks=completed_breaks,
    )


def tick(state: TimerState, now_ms: int) -> TickResult:
    """Evaluate elapsed time at ``now_ms`` without mutating ``state``.

    Why advance at most one phase:
    If the laptop sleeps or the app is frozen for hours, fast-forwarding
    through dozens of imaginary work/break cycles would inflate counters and
    confuse the user. Advancing once into IDLE and reporting ``late_ms``
    keeps the user oriented.

    Why anchor auto-start to ``state.end_time_ms``:
    Computing ``next_end = state.end_time_ms + next_duration_ms`` preserves
    exact cadence across sessions so tick polling jitter never accumulates drift.
    """
    if state.status != Status.RUNNING or state.end_time_ms is None:
        return TickResult(state=state, session_ended=False, ended_phase=None, late_ms=0)

    remaining_ms = _clamp_remaining(state.end_time_ms, now_ms, state.duration_ms)
    if remaining_ms > 0:
        updated = replace(state, remaining_ms=remaining_ms)
        return TickResult(state=updated, session_ended=False, ended_phase=None, late_ms=0)

    ended_phase = state.phase
    late_ms = max(0, now_ms - state.end_time_ms)
    advanced = next_phase(state)

    if state.settings.auto_start and late_ms < LATE_THRESHOLD_MS:
        next_end_ms = state.end_time_ms + advanced.duration_ms
        next_remaining_ms = _clamp_remaining(next_end_ms, now_ms, advanced.duration_ms)
        next_state = replace(
            advanced,
            status=Status.RUNNING,
            remaining_ms=next_remaining_ms,
            end_time_ms=next_end_ms,
        )
    else:
        next_state = advanced

    return TickResult(
        state=next_state,
        session_ended=True,
        ended_phase=ended_phase,
        late_ms=late_ms,
    )


def apply_settings(state: TimerState, settings: Settings) -> TimerState:
    """Apply validated ``settings`` to ``state``.

    Rejected while RUNNING. While IDLE, updates the active phase duration
    immediately. While PAUSED mid-session, stores the new settings for the
    NEXT session only so the paused countdown does not jump unexpectedly.
    """
    if state.status == Status.RUNNING:
        raise ValueError(MSG_SETTINGS_LOCKED)

    if state.status == Status.PAUSED:
        return replace(state, settings=settings)

    new_duration_ms = duration_for_phase(state.phase, settings)
    return replace(
        state,
        duration_ms=new_duration_ms,
        remaining_ms=new_duration_ms,
        settings=settings,
    )


def _validate_int_field(value: Any, minimum: int, maximum: int) -> tuple[int | None, str | None]:
    """Strictly parse an integer field within ``[minimum, maximum]``."""
    if value is None:
        return None, ERR_REQUIRED
    if isinstance(value, bool):
        return None, ERR_WHOLE_NUMBER
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        if len(value) > MAX_SETTING_STR_LEN:
            return None, ERR_TOO_LONG
        stripped = value.strip()
        if not stripped:
            return None, ERR_REQUIRED
        if not _SIGNED_INT_RE.match(stripped) or not stripped.isascii():
            return None, ERR_WHOLE_NUMBER
        parsed = int(stripped)
    else:
        return None, ERR_WHOLE_NUMBER

    if parsed < minimum or parsed > maximum:
        return None, f"Must be between {minimum} and {maximum}."
    return parsed, None


def validate_settings(
    raw: Mapping[str, Any],
    *,
    status: Status = Status.IDLE,
) -> ValidationResult:
    """Validate raw duration inputs and return per-field error messages."""
    if status == Status.RUNNING:
        return ValidationResult(
            valid=False,
            settings=None,
            errors={"_form": MSG_SETTINGS_LOCKED},
        )

    errors: dict[str, str] = {}
    work_val, work_err = _validate_int_field(raw.get("work_min"), MIN_WORK_MIN, MAX_WORK_MIN)
    if work_err is not None:
        errors["work_min"] = work_err

    break_val, break_err = _validate_int_field(raw.get("break_min"), MIN_BREAK_MIN, MAX_BREAK_MIN)
    if break_err is not None:
        errors["break_min"] = break_err

    long_val, long_err = _validate_int_field(
        raw.get("long_break_min"), MIN_LONG_BREAK_MIN, MAX_LONG_BREAK_MIN
    )
    if long_err is not None:
        errors["long_break_min"] = long_err

    auto_start_raw = raw.get("auto_start", DEFAULT_AUTO_START)
    auto_start = bool(auto_start_raw)

    if errors or work_val is None or break_val is None or long_val is None:
        return ValidationResult(valid=False, settings=None, errors=errors)

    return ValidationResult(
        valid=True,
        settings=Settings(
            work_min=work_val,
            break_min=break_val,
            long_break_min=long_val,
            auto_start=auto_start,
        ),
        errors={},
    )


def format_time(ms: int) -> str:
    """Format milliseconds as ``MM:SS``, rounding up to the next whole second.

    Rounding up ensures ``00:00`` appears only when ``ms <= 0``, never while
    milliseconds remain. Negative inputs clamp to ``00:00``.
    """
    if ms <= 0:
        return "00:00"
    total_seconds = (ms + MS_PER_SECOND - 1) // MS_PER_SECOND
    minutes, seconds = divmod(total_seconds, SECONDS_PER_MINUTE)
    return f"{minutes:02d}:{seconds:02d}"


def phase_label(phase: Phase) -> str:
    """Return the human-readable label for ``phase``."""
    return PHASE_LABELS[phase.value]


def phase_marker(phase: Phase) -> str:
    """Return a symbol-prefixed label so phase never relies on color alone."""
    return f"{PHASE_MARKERS[phase.value]} {PHASE_LABELS[phase.value]}"


def progress_fraction(state: TimerState) -> float:
    """Return elapsed session progress in ``[0.0, 1.0]``."""
    if state.duration_ms <= 0:
        return 0.0
    elapsed = state.duration_ms - state.remaining_ms
    ratio = elapsed / state.duration_ms
    if ratio <= 0.0:
        return 0.0
    if ratio >= 1.0:
        return 1.0
    return ratio


def cycle_position(state: TimerState) -> int:
    """Return how many dots (0..4) should be filled on the 4-dot cycle indicator."""
    if state.phase == Phase.LONG_BREAK:
        return LONG_BREAK_EVERY
    return state.completed_work % LONG_BREAK_EVERY


def to_dict(state: TimerState) -> dict[str, Any]:
    """Serialize ``TimerState`` into a JSON-compatible dictionary."""
    return {
        "schema_version": SCHEMA_VERSION,
        "phase": state.phase.value,
        "status": state.status.value,
        "duration_ms": state.duration_ms,
        "remaining_ms": state.remaining_ms,
        "end_time_ms": state.end_time_ms,
        "completed_work": state.completed_work,
        "completed_breaks": state.completed_breaks,
        "settings": {
            "work_min": state.settings.work_min,
            "break_min": state.settings.break_min,
            "long_break_min": state.settings.long_break_min,
            "auto_start": state.settings.auto_start,
        },
    }


def _is_strict_int(value: Any) -> bool:
    """Return True only for exact non-bool integers."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_int(value: Any) -> bool:
    """Return True for strict ints and guard against float NaN/Inf."""
    if isinstance(value, float):
        return False if (math.isnan(value) or math.isinf(value)) else False
    return _is_strict_int(value)


def restore_from_dict(data: Any, now_ms: int) -> tuple[TimerState, bool, bool]:
    """Deserialize and validate persisted state.

    Returns ``(state, was_corrupt, ended_while_away)``. Any tampered or invalid
    field safely falls back to defaults without raising.
    """
    if not isinstance(data, Mapping):
        return create_state(), True, False

    if data.get("schema_version") != SCHEMA_VERSION:
        return create_state(), True, False

    raw_settings = data.get("settings")
    if not isinstance(raw_settings, Mapping):
        return create_state(), True, False

    auto_start_raw = raw_settings.get("auto_start")
    if not isinstance(auto_start_raw, bool):
        return create_state(), True, False

    validated = validate_settings(raw_settings)
    if not validated.valid or validated.settings is None:
        return create_state(), True, False
    settings = validated.settings

    raw_phase = data.get("phase")
    raw_status = data.get("status")
    if not isinstance(raw_phase, str) or not isinstance(raw_status, str):
        return create_state(), True, False
    try:
        phase = Phase(raw_phase)
        status = Status(raw_status)
    except ValueError:
        return create_state(), True, False

    duration_ms = data.get("duration_ms")
    remaining_ms = data.get("remaining_ms")
    end_time_ms = data.get("end_time_ms")
    completed_work = data.get("completed_work")
    completed_breaks = data.get("completed_breaks")

    int_fields = (duration_ms, remaining_ms, completed_work, completed_breaks)
    if not all(_is_finite_int(v) for v in int_fields):
        return create_state(), True, False

    assert isinstance(duration_ms, int)
    assert isinstance(remaining_ms, int)
    assert isinstance(completed_work, int)
    assert isinstance(completed_breaks, int)

    if duration_ms < MIN_DURATION_MS or duration_ms > MAX_DURATION_MS:
        return create_state(), True, False
    if remaining_ms < 0 or remaining_ms > duration_ms:
        return create_state(), True, False
    if completed_work < 0 or completed_breaks < 0:
        return create_state(), True, False

    if status == Status.RUNNING:
        if not _is_finite_int(end_time_ms):
            return create_state(), True, False
        assert isinstance(end_time_ms, int)
        # Reject absurdly far-future end times (tampered clock/state).
        if end_time_ms - now_ms > MAX_FUTURE_END_MS:
            return create_state(), True, False

        restored = TimerState(
            phase=phase,
            status=Status.RUNNING,
            duration_ms=duration_ms,
            remaining_ms=remaining_ms,
            end_time_ms=end_time_ms,
            completed_work=completed_work,
            completed_breaks=completed_breaks,
            settings=settings,
        )
        # If the session expired while the app was closed, advance at most
        # one phase into IDLE so startup never rings or auto-runs blindly.
        if end_time_ms <= now_ms:
            return next_phase(restored), False, True

        clamped_remaining = _clamp_remaining(end_time_ms, now_ms, duration_ms)
        return replace(restored, remaining_ms=clamped_remaining), False, False

    if end_time_ms is not None:
        return create_state(), True, False

    if status == Status.IDLE:
        # Ensure IDLE state matches the configured phase duration.
        expected_duration = duration_for_phase(phase, settings)
        if duration_ms != expected_duration or remaining_ms != duration_ms:
            return create_state(), True, False

    return (
        TimerState(
            phase=phase,
            status=status,
            duration_ms=duration_ms,
            remaining_ms=remaining_ms,
            end_time_ms=None,
            completed_work=completed_work,
            completed_breaks=completed_breaks,
            settings=settings,
        ),
        False,
        False,
    )


def from_dict(data: Any, now_ms: int) -> TimerState:
    """Deserialize persisted state, returning safe defaults on invalid data."""
    state, _, _ = restore_from_dict(data, now_ms)
    return state

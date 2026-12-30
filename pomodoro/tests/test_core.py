"""Unit tests for the pure Pomodoro core state machine."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from pomodoro import core
from pomodoro.config import (
    MAX_BREAK_MIN,
    MAX_FUTURE_END_MS,
    MAX_LONG_BREAK_MIN,
    MAX_WORK_MIN,
    MIN_WORK_MIN,
    MS_PER_MINUTE,
    SCHEMA_VERSION,
)
from pomodoro.core import Phase, Settings, Status


class TestFormatTime:
    def test_zero_and_negative_clamp_to_00_00(self) -> None:
        assert core.format_time(0) == "00:00"
        assert core.format_time(-1) == "00:00"
        assert core.format_time(-60_000) == "00:00"

    def test_rounds_up_to_next_whole_second(self) -> None:
        assert core.format_time(1) == "00:01"
        assert core.format_time(999) == "00:01"
        assert core.format_time(1_000) == "00:01"
        assert core.format_time(1_001) == "00:02"

    def test_standard_and_three_digit_minutes(self) -> None:
        assert core.format_time(25 * MS_PER_MINUTE) == "25:00"
        assert core.format_time(100 * MS_PER_MINUTE) == "100:00"
        assert core.format_time(120 * MS_PER_MINUTE) == "120:00"


class TestStateMachine:
    def test_start_tick_pause_resume_immutability(self) -> None:
        initial = core.create_state()
        assert initial.phase == Phase.WORK
        assert initial.status == Status.IDLE
        assert initial.remaining_ms == 25 * MS_PER_MINUTE

        running = core.start(initial, now_ms=10_000)
        assert initial.status == Status.IDLE
        assert running.status == Status.RUNNING
        assert running.end_time_ms == 10_000 + 25 * MS_PER_MINUTE

        # Calling start again while running is a no-op
        assert core.start(running, now_ms=11_000) == running

        t1 = core.tick(running, now_ms=15_000)
        assert not t1.session_ended
        assert t1.state.remaining_ms == 25 * MS_PER_MINUTE - 5_000

        paused = core.pause(t1.state, now_ms=20_000)
        assert paused.status == Status.PAUSED
        assert paused.end_time_ms is None
        assert paused.remaining_ms == 25 * MS_PER_MINUTE - 10_000

        # Ticking while paused with a much larger now_ms does not change remainder
        t_paused = core.tick(paused, now_ms=9_999_999)
        assert not t_paused.session_ended
        assert t_paused.state == paused

        resumed = core.toggle(paused, now_ms=50_000)
        assert resumed.status == Status.RUNNING
        assert resumed.end_time_ms == 50_000 + paused.remaining_ms

        t2 = core.tick(resumed, now_ms=55_000)
        assert t2.state.remaining_ms == 25 * MS_PER_MINUTE - 15_000

        # Toggle while running pauses
        paused2 = core.toggle(t2.state, now_ms=56_000)
        assert paused2.status == Status.PAUSED
        assert paused2.remaining_ms == 25 * MS_PER_MINUTE - 16_000

        # Pause while not running is a no-op
        assert core.pause(paused2, now_ms=60_000) == paused2

        # Frozen dataclass enforces immutability
        with pytest.raises(FrozenInstanceError):
            paused2.remaining_ms = 0  # type: ignore[misc]

    def test_drift_independence_across_10000_irregular_ticks(self) -> None:
        settings = Settings(work_min=25, break_min=5, long_break_min=10)
        state_many = core.start(core.create_state(settings), now_ms=1_000_000)
        state_single = state_many

        t = 1_000_000
        for idx in range(10_000):
            # Irregular increments between 10ms and 199ms
            t += 10 + (idx * 37) % 190
            res = core.tick(state_many, now_ms=t)
            assert not res.session_ended
            state_many = res.state

        single_res = core.tick(state_single, now_ms=t)
        assert state_many.remaining_ms == single_res.state.remaining_ms
        assert state_many.end_time_ms == single_res.state.end_time_ms

    def test_session_end_boundary_and_no_double_counting(self) -> None:
        settings = Settings(work_min=1, break_min=1, long_break_min=2, auto_start=False)
        running = core.start(core.create_state(settings), now_ms=0)
        end_ms = MS_PER_MINUTE

        before = core.tick(running, now_ms=end_ms - 1)
        assert not before.session_ended
        assert before.state.remaining_ms == 1
        assert before.state.completed_work == 0

        at_end = core.tick(before.state, now_ms=end_ms)
        assert at_end.session_ended
        assert at_end.ended_phase == Phase.WORK
        assert at_end.late_ms == 0
        assert at_end.state.phase == Phase.BREAK
        assert at_end.state.status == Status.IDLE
        assert at_end.state.completed_work == 1

        # Repeated ticks after session end must not double-count
        for extra in range(5):
            again = core.tick(at_end.state, now_ms=end_ms + (extra + 1) * 250)
            assert not again.session_ended
            assert again.state.completed_work == 1
            assert again.state.phase == Phase.BREAK

    def test_two_full_cycles_yield_two_long_breaks(self) -> None:
        settings = Settings(work_min=1, break_min=1, long_break_min=2, auto_start=False)
        state = core.create_state(settings)
        observed_phases: list[Phase] = [state.phase]

        now = 0
        for _ in range(16):
            state = core.start(state, now_ms=now)
            now += state.duration_ms
            res = core.tick(state, now_ms=now)
            assert res.session_ended
            state = res.state
            observed_phases.append(state.phase)

        expected = [
            Phase.WORK,
            Phase.BREAK,
            Phase.WORK,
            Phase.BREAK,
            Phase.WORK,
            Phase.BREAK,
            Phase.WORK,
            Phase.LONG_BREAK,
            Phase.WORK,
            Phase.BREAK,
            Phase.WORK,
            Phase.BREAK,
            Phase.WORK,
            Phase.BREAK,
            Phase.WORK,
            Phase.LONG_BREAK,
            Phase.WORK,
        ]
        assert observed_phases == expected
        assert state.completed_work == 8
        assert state.completed_breaks == 8
        assert observed_phases.count(Phase.LONG_BREAK) == 2

    def test_stop_and_reset(self) -> None:
        settings = Settings(work_min=10, break_min=5, long_break_min=15)
        state = core.start(core.create_state(settings), now_ms=0)
        state = core.tick(state, now_ms=10 * MS_PER_MINUTE).state
        assert state.phase == Phase.BREAK
        assert state.completed_work == 1

        # Start break, tick partway, then stop: keeps counters & current phase duration
        state = core.start(state, now_ms=700_000)
        state = core.tick(state, now_ms=730_000).state
        stopped = core.stop(state)
        assert stopped.phase == Phase.BREAK
        assert stopped.status == Status.IDLE
        assert stopped.duration_ms == 5 * MS_PER_MINUTE
        assert stopped.remaining_ms == 5 * MS_PER_MINUTE
        assert stopped.end_time_ms is None
        assert stopped.completed_work == 1

        # Reset with preserved settings clears counters and goes to WORK/IDLE
        reset_keep = core.reset(stopped.settings)
        assert reset_keep.phase == Phase.WORK
        assert reset_keep.status == Status.IDLE
        assert reset_keep.completed_work == 0
        assert reset_keep.completed_breaks == 0
        assert reset_keep.settings == settings

        # Reset with None restores default settings
        reset_default = core.reset(None)
        assert reset_default.settings == Settings()

    def test_auto_start_anchors_next_end_time_without_drift(self) -> None:
        settings = Settings(work_min=1, break_min=2, long_break_min=3, auto_start=True)
        state = core.start(core.create_state(settings), now_ms=1_000)
        exact_end = 1_000 + MS_PER_MINUTE

        # Tick arrives 150ms late
        res = core.tick(state, now_ms=exact_end + 150)
        assert res.session_ended
        assert res.late_ms == 150
        assert res.state.phase == Phase.BREAK
        assert res.state.status == Status.RUNNING
        # Next end is exact_end + 2 min, NOT (exact_end + 150) + 2 min
        assert res.state.end_time_ms == exact_end + 2 * MS_PER_MINUTE
        assert res.state.remaining_ms == 2 * MS_PER_MINUTE - 150

    def test_late_tick_3_hours_after_end_advances_only_one_phase(self) -> None:
        settings = Settings(work_min=1, break_min=1, long_break_min=2, auto_start=True)
        state = core.start(core.create_state(settings), now_ms=0)
        three_hours_ms = 3 * 60 * MS_PER_MINUTE
        res = core.tick(state, now_ms=MS_PER_MINUTE + three_hours_ms)

        assert res.session_ended
        assert res.ended_phase == Phase.WORK
        assert res.late_ms == three_hours_ms
        assert res.state.phase == Phase.BREAK
        assert res.state.status == Status.IDLE
        assert res.state.completed_work == 1
        assert res.state.completed_breaks == 0

    def test_backward_clock_jump_clamps_remaining_to_duration(self) -> None:
        state = core.start(core.create_state(), now_ms=1_000_000)
        # Clock jumps backward by 10 hours
        res = core.tick(state, now_ms=1_000_000 - 10 * 3_600_000)
        assert not res.session_ended
        assert res.state.remaining_ms == state.duration_ms
        assert res.state.remaining_ms > 0


class TestValidationAndSettings:
    def test_valid_and_boundary_settings(self) -> None:
        res_min = core.validate_settings(
            {
                "work_min": str(MIN_WORK_MIN),
                "break_min": "1",
                "long_break_min": 1,
                "auto_start": True,
            }
        )
        assert res_min.valid
        assert res_min.settings == Settings(1, 1, 1, True)

        res_max = core.validate_settings(
            {
                "work_min": str(MAX_WORK_MIN),
                "break_min": str(MAX_BREAK_MIN),
                "long_break_min": f" {MAX_LONG_BREAK_MIN} ",
                "auto_start": False,
            }
        )
        assert res_max.valid
        assert res_max.settings == Settings(MAX_WORK_MIN, MAX_BREAK_MIN, MAX_LONG_BREAK_MIN, False)

    @pytest.mark.parametrize(
        "bad_val",
        [
            0,
            "0",
            -5,
            "-5",
            1.5,
            "1.5",
            "",
            "   ",
            "abc",
            "1e1",
            None,
            True,
            False,
            "1" * 100,
            999,
            "999",
            [],
        ],
    )
    def test_invalid_work_values_rejected(self, bad_val: Any) -> None:
        res = core.validate_settings(
            {"work_min": bad_val, "break_min": "5", "long_break_min": "10"}
        )
        assert not res.valid
        assert res.settings is None
        assert "work_min" in res.errors

    def test_break_and_long_break_ranges_enforced(self) -> None:
        res = core.validate_settings({"work_min": "25", "break_min": "61", "long_break_min": "121"})
        assert not res.valid
        assert "break_min" in res.errors
        assert "long_break_min" in res.errors

    def test_rejected_while_running(self) -> None:
        res = core.validate_settings(
            {"work_min": "25", "break_min": "5", "long_break_min": "10"},
            status=Status.RUNNING,
        )
        assert not res.valid
        assert "_form" in res.errors

        running = core.start(core.create_state(), now_ms=0)
        with pytest.raises(ValueError):
            core.apply_settings(running, Settings(30, 5, 10))

    def test_apply_settings_idle_vs_paused(self) -> None:
        idle = core.create_state()
        updated_idle = core.apply_settings(idle, Settings(30, 6, 12, True))
        assert updated_idle.duration_ms == 30 * MS_PER_MINUTE
        assert updated_idle.remaining_ms == 30 * MS_PER_MINUTE

        running = core.start(idle, now_ms=0)
        paused = core.pause(running, now_ms=60_000)
        updated_paused = core.apply_settings(paused, Settings(45, 5, 15, False))
        # Paused session preserves remaining time; new settings apply to NEXT session
        assert updated_paused.duration_ms == 25 * MS_PER_MINUTE
        assert updated_paused.remaining_ms == 24 * MS_PER_MINUTE
        assert updated_paused.settings.work_min == 45


class TestPersistenceSerialization:
    def test_round_trip_idle_paused_running(self) -> None:
        settings = Settings(30, 7, 14, True)
        idle = core.create_state(settings)
        assert core.from_dict(core.to_dict(idle), now_ms=100) == idle

        running = core.start(idle, now_ms=1_000)
        paused = core.pause(running, now_ms=61_000)
        assert core.from_dict(core.to_dict(paused), now_ms=200_000) == paused

        running2 = core.start(paused, now_ms=200_000)
        restored_running = core.from_dict(core.to_dict(running2), now_ms=210_000)
        assert restored_running.status == Status.RUNNING
        assert restored_running.remaining_ms == running2.remaining_ms - 10_000

    def test_stored_running_past_end_advances_one_phase_into_idle(self) -> None:
        settings = Settings(work_min=1, break_min=5, long_break_min=10, auto_start=True)
        running = core.start(core.create_state(settings), now_ms=0)
        raw = core.to_dict(running)

        restored, corrupt, away = core.restore_from_dict(raw, now_ms=10 * MS_PER_MINUTE)
        assert not corrupt
        assert away
        assert restored.phase == Phase.BREAK
        assert restored.status == Status.IDLE
        assert restored.completed_work == 1

    @pytest.mark.parametrize(
        "mutator",
        [
            lambda d: d.update({"schema_version": SCHEMA_VERSION + 1}),
            lambda d: d.update({"phase": 123}),
            lambda d: d.update({"phase": "unknown"}),
            lambda d: d.update({"status": "flying"}),
            lambda d: d.update({"remaining_ms": -1}),
            lambda d: d.update({"remaining_ms": d["duration_ms"] + 1}),
            lambda d: d.update({"duration_ms": 0}),
            lambda d: d.update({"duration_ms": float("nan")}),
            lambda d: d.update({"completed_work": -2}),
            lambda d: d.update({"completed_breaks": True}),
            lambda d: d.update({"end_time_ms": 12345}),
            lambda d: d.update({"settings": "bad"}),
            lambda d: d["settings"].update({"auto_start": "yes"}),
            lambda d: d["settings"].update({"work_min": 999}),
            lambda d: d.update({"duration_ms": 60_000, "remaining_ms": 60_000}),  # IDLE mismatch
        ],
    )
    def test_tampered_data_falls_back_to_defaults(self, mutator: Any) -> None:
        data = core.to_dict(core.create_state())
        mutator(data)
        restored, corrupt, away = core.restore_from_dict(data, now_ms=1_000)
        assert corrupt
        assert not away
        assert restored == core.create_state()

    def test_tampered_running_state_edge_cases(self) -> None:
        base = core.to_dict(core.start(core.create_state(), now_ms=1_000))

        far_future = dict(base, end_time_ms=1_000 + MAX_FUTURE_END_MS + 1)
        assert core.restore_from_dict(far_future, now_ms=1_000)[1] is True

        bad_end = dict(base, end_time_ms=None)
        assert core.restore_from_dict(bad_end, now_ms=1_000)[1] is True

        assert core.restore_from_dict("not a dict", now_ms=1_000)[1] is True


class TestHelpers:
    def test_labels_progress_and_cycle_position(self) -> None:
        assert core.phase_label(Phase.WORK) == "Work"
        assert core.phase_label(Phase.BREAK) == "Break"
        assert core.phase_label(Phase.LONG_BREAK) == "Long Break"
        assert "Work" in core.phase_marker(Phase.WORK)
        assert "Break" in core.phase_marker(Phase.BREAK)
        assert "Long Break" in core.phase_marker(Phase.LONG_BREAK)

        state = core.create_state(Settings(work_min=2, break_min=1, long_break_min=2))
        assert core.progress_fraction(state) == 0.0
        assert core.cycle_position(state) == 0

        running = core.start(state, now_ms=0)
        half = core.tick(running, now_ms=MS_PER_MINUTE).state
        assert core.progress_fraction(half) == pytest.approx(0.5)

        zero_dur = core.TimerState(
            phase=Phase.WORK,
            status=Status.IDLE,
            duration_ms=0,
            remaining_ms=0,
            end_time_ms=None,
            completed_work=0,
            completed_breaks=0,
            settings=Settings(),
        )
        assert core.progress_fraction(zero_dur) == 0.0

        # Overflowed remaining clamps to 0.0; negative remaining clamps to 1.0
        over = core.TimerState(
            phase=Phase.WORK,
            status=Status.IDLE,
            duration_ms=100,
            remaining_ms=200,
            end_time_ms=None,
            completed_work=0,
            completed_breaks=0,
            settings=Settings(),
        )
        assert core.progress_fraction(over) == 0.0
        under = core.TimerState(
            phase=Phase.WORK,
            status=Status.IDLE,
            duration_ms=100,
            remaining_ms=-10,
            end_time_ms=None,
            completed_work=0,
            completed_breaks=0,
            settings=Settings(),
        )
        assert core.progress_fraction(under) == 1.0

        # Long break shows all 4 dots filled
        lb = core.TimerState(
            phase=Phase.LONG_BREAK,
            status=Status.IDLE,
            duration_ms=60_000,
            remaining_ms=60_000,
            end_time_ms=None,
            completed_work=4,
            completed_breaks=3,
            settings=Settings(),
        )
        assert core.cycle_position(lb) == 4

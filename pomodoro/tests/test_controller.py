"""Unit tests for PomodoroController using fake ports."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pomodoro import core
from pomodoro.audio import ChimeKind
from pomodoro.config import (
    LATE_THRESHOLD_MS,
    MS_PER_MINUTE,
    MSG_AWAY,
    MSG_BREAK_COMPLETE,
    MSG_LONG_BREAK_COMPLETE,
    MSG_LONG_BREAK_STARTED,
    MSG_STORAGE_CORRUPT,
    MSG_STORAGE_UNAVAILABLE,
    MSG_WORK_COMPLETE,
)
from pomodoro.controller import ControllerSnapshot, PomodoroController
from pomodoro.core import Phase, Settings, Status
from pomodoro.storage import StorageError


class FakeClock:
    def __init__(self, initial_ms: int = 1_000_000) -> None:
        self.now = initial_ms

    def now_ms(self) -> int:
        return self.now

    def advance(self, delta_ms: int) -> None:
        self.now += delta_ms


class FakeAudio:
    def __init__(self) -> None:
        self.played: list[ChimeKind] = []
        self.unlock_calls = 0
        self.muted = False
        self.volume = 0.35
        self.cleaned_up = False

    def play(self, kind: ChimeKind) -> None:
        self.played.append(kind)

    def unlock(self) -> None:
        self.unlock_calls += 1

    def set_muted(self, muted: bool) -> None:
        self.muted = muted

    def set_volume(self, volume: float) -> None:
        self.volume = volume

    def cleanup(self) -> None:
        self.cleaned_up = True


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def notify(self, title: str, body: str) -> None:
        self.sent.append((title, body))


class FakeStorage:
    def __init__(
        self,
        initial: dict[str, Any] | None = None,
        *,
        fail_load: bool = False,
        fail_save: bool = False,
        notice: str | None = None,
    ) -> None:
        self.data = initial
        self.fail_load = fail_load
        self.fail_save = fail_save
        self.last_notice = notice
        self.save_count = 0

    def load(self) -> dict[str, Any] | None:
        if self.fail_load:
            raise StorageError("disk unreadable")
        return self.data

    def save(self, state_dict: dict[str, Any]) -> None:
        if self.fail_save:
            raise StorageError("disk full")
        self.save_count += 1
        self.data = state_dict


class FakeScheduler:
    def __init__(self) -> None:
        self._next_id = 1
        self.scheduled: dict[int, tuple[int, Callable[[], None]]] = {}
        self.cancelled: list[int] = []

    def after(self, ms: int, callback: Callable[[], None]) -> int:
        handle = self._next_id
        self._next_id += 1
        self.scheduled[handle] = (ms, callback)
        return handle

    def cancel(self, handle: Any) -> None:
        if handle in self.scheduled:
            del self.scheduled[handle]
        self.cancelled.append(handle)

    def fire_next(self) -> None:
        if not self.scheduled:
            return
        handle = next(iter(self.scheduled))
        _, cb = self.scheduled.pop(handle)
        cb()


def _make_controller(
    *,
    clock: FakeClock | None = None,
    audio: FakeAudio | None = None,
    notifier: FakeNotifier | None = None,
    storage: FakeStorage | None = None,
    scheduler: FakeScheduler | None = None,
    defaults: Settings | None = None,
) -> tuple[
    PomodoroController,
    FakeClock,
    FakeAudio,
    FakeNotifier,
    FakeStorage,
    FakeScheduler,
]:
    c = clock or FakeClock()
    a = audio or FakeAudio()
    n = notifier or FakeNotifier()
    s = storage or FakeStorage()
    sch = scheduler or FakeScheduler()
    ctrl = PomodoroController(c, a, n, s, sch, settings_defaults=defaults)
    return ctrl, c, a, n, s, sch


def test_tick_loop_lifecycle_and_no_duplicate_loops() -> None:
    ctrl, clock, _, _, storage, sched = _make_controller()
    assert len(sched.scheduled) == 0

    # Rapid Start/Pause/Start toggles must never leave >1 scheduled tick
    ctrl.toggle()
    assert len(sched.scheduled) == 1
    ctrl.toggle()
    assert len(sched.scheduled) == 0
    ctrl.toggle()
    assert len(sched.scheduled) == 1

    # Non-ending ticks do NOT persist to disk
    saves_after_start = storage.save_count
    clock.advance(500)
    sched.fire_next()
    assert storage.save_count == saves_after_start
    assert len(sched.scheduled) == 1

    # Stop cancels scheduled callback and saves once
    ctrl.stop()
    assert len(sched.scheduled) == 0
    assert storage.save_count == saves_after_start + 1


def test_session_end_chime_notifications_and_messages() -> None:
    defaults = Settings(work_min=1, break_min=1, long_break_min=2, auto_start=False)
    ctrl, clock, audio, notifier, storage, sched = _make_controller(defaults=defaults)
    ctrl.set_desktop_notifications(True)
    ctrl.set_bring_to_front(True)

    snapshots: list[ControllerSnapshot] = []
    unsub = ctrl.subscribe(snapshots.append)

    ctrl.toggle()
    saves_before_end = storage.save_count

    clock.advance(MS_PER_MINUTE)
    sched.fire_next()

    assert audio.played == [ChimeKind.WORK_END]
    assert len(notifier.sent) == 1
    assert ctrl.message == MSG_WORK_COMPLETE
    assert storage.save_count == saves_before_end + 1
    assert len(sched.scheduled) == 0
    assert snapshots[-1].bring_to_front_seq == 1

    # Next: break completes -> BREAK_END chime
    ctrl.toggle()
    clock.advance(MS_PER_MINUTE)
    sched.fire_next()
    assert audio.played == [ChimeKind.WORK_END, ChimeKind.BREAK_END]
    assert ctrl.message == MSG_BREAK_COMPLETE

    # Run through to the 4th work session -> long break message
    for _ in range(3):
        ctrl.toggle()
        clock.advance(MS_PER_MINUTE)
        sched.fire_next()
        if ctrl.state.phase == Phase.BREAK:
            ctrl.toggle()
            clock.advance(MS_PER_MINUTE)
            sched.fire_next()

    assert ctrl.state.phase == Phase.LONG_BREAK
    assert ctrl.message == MSG_LONG_BREAK_STARTED

    # Long break completes
    ctrl.toggle()
    clock.advance(2 * MS_PER_MINUTE)
    sched.fire_next()
    assert ctrl.state.phase == Phase.WORK
    assert ctrl.message == MSG_LONG_BREAK_COMPLETE

    unsub()


def test_late_session_end_while_running_does_not_ring() -> None:
    defaults = Settings(work_min=1, break_min=1, long_break_min=2, auto_start=True)
    ctrl, clock, audio, notifier, _, sched = _make_controller(defaults=defaults)
    ctrl.set_desktop_notifications(True)

    ctrl.toggle()
    clock.advance(MS_PER_MINUTE + LATE_THRESHOLD_MS + 10_000)
    sched.fire_next()

    assert audio.played == []
    assert notifier.sent == []
    assert ctrl.message == MSG_AWAY
    assert ctrl.state.status == Status.IDLE
    assert ctrl.state.phase == Phase.BREAK


def test_startup_late_restore_does_not_ring_and_shows_away_message() -> None:
    past_running = core.start(core.create_state(Settings(work_min=1)), now_ms=1_000)
    raw = core.to_dict(past_running)
    raw["preferences"] = {
        "mute": False,
        "volume": 0.5,
        "bring_to_front": True,
        "desktop_notifications": True,
    }

    clock = FakeClock(initial_ms=1_000 + 10 * MS_PER_MINUTE)
    storage = FakeStorage(initial=raw)
    ctrl, _, audio, notifier, _, sched = _make_controller(clock=clock, storage=storage)

    assert audio.played == []
    assert notifier.sent == []
    assert ctrl.message == MSG_AWAY
    assert ctrl.state.phase == Phase.BREAK
    assert ctrl.state.status == Status.IDLE
    assert len(sched.scheduled) == 0


def test_startup_running_not_yet_ended_resumes_tick_loop() -> None:
    running = core.start(core.create_state(Settings(work_min=5)), now_ms=1_000)
    raw = core.to_dict(running)
    clock = FakeClock(initial_ms=61_000)
    storage = FakeStorage(initial=raw)
    ctrl, _, _, _, _, sched = _make_controller(clock=clock, storage=storage)

    assert ctrl.state.status == Status.RUNNING
    assert ctrl.state.remaining_ms == 4 * MS_PER_MINUTE
    assert len(sched.scheduled) == 1


def test_storage_failure_and_corrupt_notice_keep_app_working() -> None:
    storage_err = FakeStorage(fail_load=True, fail_save=True)
    ctrl, _, _, _, _, _ = _make_controller(storage=storage_err)
    assert ctrl.notice == MSG_STORAGE_UNAVAILABLE

    ctrl.toggle()
    assert ctrl.state.status == Status.RUNNING

    # Corrupt JSON payload falls back cleanly with notice
    corrupt_storage = FakeStorage(initial={"schema_version": 999})
    ctrl2, _, _, _, _, _ = _make_controller(storage=corrupt_storage)
    assert ctrl2.notice == MSG_STORAGE_CORRUPT
    assert ctrl2.state == core.create_state()


def test_settings_preferences_test_sound_and_shutdown() -> None:
    ctrl, _, audio, _, storage, sched = _make_controller()

    res = ctrl.apply_settings({"work_min": "30", "break_min": "5", "long_break_min": "15"})
    assert res.valid
    assert ctrl.state.duration_ms == 30 * MS_PER_MINUTE

    bad = ctrl.apply_settings({"work_min": "0", "break_min": "5", "long_break_min": "15"})
    assert not bad.valid

    ctrl.set_auto_start(True)
    ctrl.set_mute(True)
    ctrl.set_volume(0.8)
    assert audio.muted is True
    assert audio.volume == 0.8

    ctrl.test_sound()
    assert audio.played == [ChimeKind.WORK_END]

    ctrl.toggle()
    assert len(sched.scheduled) == 1
    saves_before_shutdown = storage.save_count
    ctrl.shutdown()
    assert len(sched.scheduled) == 0
    assert storage.save_count == saves_before_shutdown + 1
    assert audio.cleaned_up is True

    # Second shutdown is a safe no-op
    ctrl.shutdown()
    assert storage.save_count == saves_before_shutdown + 1

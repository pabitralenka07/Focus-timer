"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const Timer = require("../timer.js");

const {
  PHASE,
  STATUS,
  DEFAULT_SETTINGS,
  LIMITS,
  MS_PER_MINUTE,
  LATE_THRESHOLD_MS,
  MAX_FUTURE_END_MS,
  SCHEMA_VERSION,
} = Timer;

test("formatTime formats boundaries, rounds up, supports >=100 min, and clamps negatives", () => {
  assert.equal(Timer.formatTime(0), "00:00");
  assert.equal(Timer.formatTime(1), "00:01");
  assert.equal(Timer.formatTime(999), "00:01");
  assert.equal(Timer.formatTime(1000), "00:01");
  assert.equal(Timer.formatTime(1001), "00:02");
  assert.equal(Timer.formatTime(25 * MS_PER_MINUTE), "25:00");
  assert.equal(Timer.formatTime(100 * MS_PER_MINUTE), "100:00");
  assert.equal(Timer.formatTime(-1), "00:00");
  assert.equal(Timer.formatTime(-60000), "00:00");
  assert.equal(Timer.formatTime(Number.NaN), "00:00");
});

test("start, tick, pause, and resume preserve remainder and never mutate input", () => {
  const initial = Timer.createState();
  assert.equal(initial.phase, PHASE.WORK);
  assert.equal(initial.status, STATUS.IDLE);
  assert.equal(initial.remainingMs, 25 * MS_PER_MINUTE);

  const running = Timer.start(initial, 10_000);
  assert.equal(initial.status, STATUS.IDLE);
  assert.equal(running.status, STATUS.RUNNING);
  assert.equal(running.endTime, 10_000 + 25 * MS_PER_MINUTE);

  // Starting again while running is a no-op
  assert.equal(Timer.start(running, 11_000), running);

  const t1 = Timer.tick(running, 15_000);
  assert.equal(t1.sessionEnded, false);
  assert.equal(t1.state.remainingMs, 25 * MS_PER_MINUTE - 5_000);

  const paused = Timer.pause(t1.state, 20_000);
  assert.equal(paused.status, STATUS.PAUSED);
  assert.equal(paused.endTime, null);
  assert.equal(paused.remainingMs, 25 * MS_PER_MINUTE - 10_000);

  // Ticking while paused with a much larger `now` does not alter remainingMs
  const tPaused = Timer.tick(paused, 9_999_999);
  assert.equal(tPaused.sessionEnded, false);
  assert.equal(tPaused.state.remainingMs, paused.remainingMs);

  const resumed = Timer.toggle(paused, 50_000);
  assert.equal(resumed.status, STATUS.RUNNING);
  assert.equal(resumed.endTime, 50_000 + paused.remainingMs);

  const t2 = Timer.tick(resumed, 55_000);
  assert.equal(t2.state.remainingMs, 25 * MS_PER_MINUTE - 15_000);

  // Toggle while running pauses
  const paused2 = Timer.toggle(t2.state, 56_000);
  assert.equal(paused2.status, STATUS.PAUSED);
  assert.equal(paused2.remainingMs, 25 * MS_PER_MINUTE - 16_000);

  assert.throws(() => {
    paused2.remainingMs = 0;
  }, TypeError);
});

test("drift independence across 10,000 irregular ticks", () => {
  const running = Timer.start(Timer.createState(), 1_000_000);
  let stepped = running;
  let now = 1_000_000;

  for (let i = 0; i < 10_000; i += 1) {
    now += 10 + ((i * 37) % 190);
    const res = Timer.tick(stepped, now);
    assert.equal(res.sessionEnded, false);
    stepped = res.state;
  }

  const single = Timer.tick(running, now);
  assert.equal(stepped.remainingMs, single.state.remainingMs);
  assert.equal(stepped.endTime, single.state.endTime);
});

test("session end exact boundary (1ms before vs at endTime) and no double-counting", () => {
  const settings = { workMin: 1, breakMin: 1, longBreakMin: 2, autoStart: false };
  const running = Timer.start(Timer.createState(settings), 0);
  const endTime = MS_PER_MINUTE;

  const before = Timer.tick(running, endTime - 1);
  assert.equal(before.sessionEnded, false);
  assert.equal(before.state.remainingMs, 1);
  assert.equal(before.state.completedWork, 0);

  const atEnd = Timer.tick(before.state, endTime);
  assert.equal(atEnd.sessionEnded, true);
  assert.equal(atEnd.endedPhase, PHASE.WORK);
  assert.equal(atEnd.lateMs, 0);
  assert.equal(atEnd.state.phase, PHASE.BREAK);
  assert.equal(atEnd.state.status, STATUS.IDLE);
  assert.equal(atEnd.state.completedWork, 1);

  for (let i = 1; i <= 5; i += 1) {
    const extra = Timer.tick(atEnd.state, endTime + i * 250);
    assert.equal(extra.sessionEnded, false);
    assert.equal(extra.state.completedWork, 1);
    assert.equal(extra.state.phase, PHASE.BREAK);
  }
});

test("cycle rules produce a long break every 4th break across 2 full cycles", () => {
  const settings = { workMin: 1, breakMin: 1, longBreakMin: 2, autoStart: false };
  let state = Timer.createState(settings);
  const phases = [state.phase];
  let now = 0;

  for (let i = 0; i < 16; i += 1) {
    state = Timer.start(state, now);
    now += state.durationMs;
    const res = Timer.tick(state, now);
    assert.equal(res.sessionEnded, true);
    state = res.state;
    phases.push(state.phase);
  }

  assert.deepEqual(phases, [
    PHASE.WORK,
    PHASE.BREAK,
    PHASE.WORK,
    PHASE.BREAK,
    PHASE.WORK,
    PHASE.BREAK,
    PHASE.WORK,
    PHASE.LONG_BREAK,
    PHASE.WORK,
    PHASE.BREAK,
    PHASE.WORK,
    PHASE.BREAK,
    PHASE.WORK,
    PHASE.BREAK,
    PHASE.WORK,
    PHASE.LONG_BREAK,
    PHASE.WORK,
  ]);
  assert.equal(state.completedWork, 8);
  assert.equal(state.completedBreaks, 8);
});

test("stop restores current phase duration and keeps counters; reset clears everything", () => {
  const custom = { workMin: 10, breakMin: 5, longBreakMin: 15, autoStart: false };
  let state = Timer.start(Timer.createState(custom), 0);
  state = Timer.tick(state, 10 * MS_PER_MINUTE).state;
  assert.equal(state.phase, PHASE.BREAK);
  assert.equal(state.completedWork, 1);

  state = Timer.start(state, 700_000);
  state = Timer.tick(state, 730_000).state;

  const stopped = Timer.stop(state);
  assert.equal(stopped.phase, PHASE.BREAK);
  assert.equal(stopped.status, STATUS.IDLE);
  assert.equal(stopped.durationMs, 5 * MS_PER_MINUTE);
  assert.equal(stopped.remainingMs, 5 * MS_PER_MINUTE);
  assert.equal(stopped.endTime, null);
  assert.equal(stopped.completedWork, 1);

  const resetDefaults = Timer.reset();
  assert.equal(resetDefaults.phase, PHASE.WORK);
  assert.equal(resetDefaults.status, STATUS.IDLE);
  assert.equal(resetDefaults.completedWork, 0);
  assert.equal(resetDefaults.completedBreaks, 0);
  assert.deepEqual(resetDefaults.settings, DEFAULT_SETTINGS);

  const resetKeep = Timer.reset(stopped.settings);
  assert.deepEqual(resetKeep.settings, custom);
});

test("auto-start anchors next endTime to previous endTime; auto-start off gives idle", () => {
  const autoOn = { workMin: 1, breakMin: 2, longBreakMin: 3, autoStart: true };
  const running = Timer.start(Timer.createState(autoOn), 1_000);
  const exactEnd = 1_000 + MS_PER_MINUTE;

  const res = Timer.tick(running, exactEnd + 150);
  assert.equal(res.sessionEnded, true);
  assert.equal(res.lateMs, 150);
  assert.equal(res.state.phase, PHASE.BREAK);
  assert.equal(res.state.status, STATUS.RUNNING);
  assert.equal(res.state.endTime, exactEnd + 2 * MS_PER_MINUTE);
  assert.equal(res.state.remainingMs, 2 * MS_PER_MINUTE - 150);
});

test("late tick (3 hours after end) advances only one phase and reports lateness", () => {
  const autoOn = { workMin: 1, breakMin: 1, longBreakMin: 2, autoStart: true };
  const running = Timer.start(Timer.createState(autoOn), 0);
  const threeHoursMs = 3 * 60 * MS_PER_MINUTE;

  const res = Timer.tick(running, MS_PER_MINUTE + threeHoursMs);
  assert.equal(res.sessionEnded, true);
  assert.equal(res.endedPhase, PHASE.WORK);
  assert.equal(res.lateMs, threeHoursMs);
  assert.ok(res.lateMs >= LATE_THRESHOLD_MS);
  assert.equal(res.state.phase, PHASE.BREAK);
  assert.equal(res.state.status, STATUS.IDLE);
  assert.equal(res.state.completedWork, 1);
  assert.equal(res.state.completedBreaks, 0);
});

test("backward clock jump clamps remainingMs to durationMs", () => {
  const running = Timer.start(Timer.createState(), 1_000_000);
  const res = Timer.tick(running, 1_000_000 - 10 * 3_600_000);
  assert.equal(res.sessionEnded, false);
  assert.equal(res.state.remainingMs, running.durationMs);
});

test("validateSettings enforces integer boundaries and rejects running status", () => {
  const minValid = Timer.validateSettings({
    workMin: String(LIMITS.WORK_MIN),
    breakMin: "1",
    longBreakMin: 1,
    autoStart: true,
  });
  assert.equal(minValid.valid, true);
  assert.deepEqual(minValid.settings, {
    workMin: 1,
    breakMin: 1,
    longBreakMin: 1,
    autoStart: true,
  });

  const maxValid = Timer.validateSettings({
    workMin: LIMITS.WORK_MAX,
    breakMin: String(LIMITS.BREAK_MAX),
    longBreakMin: ` ${LIMITS.LONG_BREAK_MAX} `,
    autoStart: false,
  });
  assert.equal(maxValid.valid, true);

  const badInputs = [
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
    null,
    undefined,
    true,
    "999",
    121,
    "12345678901234567890",
  ];
  for (const bad of badInputs) {
    const res = Timer.validateSettings({
      workMin: bad,
      breakMin: "5",
      longBreakMin: "10",
    });
    assert.equal(res.valid, false, `Expected ${String(bad)} to fail validation`);
    assert.ok(res.errors.workMin);
  }

  const outOfRange = Timer.validateSettings({
    workMin: "25",
    breakMin: "61",
    longBreakMin: "121",
  });
  assert.equal(outOfRange.valid, false);
  assert.ok(outOfRange.errors.breakMin);
  assert.ok(outOfRange.errors.longBreakMin);

  const locked = Timer.validateSettings(
    { workMin: "25", breakMin: "5", longBreakMin: "10" },
    STATUS.RUNNING
  );
  assert.equal(locked.valid, false);
  assert.ok(locked.errors._form);

  const running = Timer.start(Timer.createState(), 0);
  assert.throws(() => {
    Timer.applySettings(running, { workMin: 30, breakMin: 5, longBreakMin: 10, autoStart: false });
  });

  // While paused mid-session, applySettings updates settings for the NEXT session only
  const paused = Timer.pause(running, 60_000);
  const pausedUpdated = Timer.applySettings(paused, {
    workMin: 40,
    breakMin: 5,
    longBreakMin: 10,
    autoStart: false,
  });
  assert.equal(pausedUpdated.durationMs, 25 * MS_PER_MINUTE);
  assert.equal(pausedUpdated.remainingMs, 24 * MS_PER_MINUTE);
  assert.equal(pausedUpdated.settings.workMin, 40);
});

test("serialize and deserialize round trip, corrupt/tampered fallback, and expired running state", () => {
  const custom = { workMin: 30, breakMin: 7, longBreakMin: 14, autoStart: true };
  const idle = Timer.createState(custom);
  const roundIdle = Timer.deserialize(Timer.serialize(idle), 100);
  assert.equal(roundIdle.wasCorrupt, false);
  assert.equal(roundIdle.endedWhileAway, false);
  assert.deepEqual(roundIdle.state, idle);

  const running = Timer.start(idle, 1_000);
  const roundRunning = Timer.deserialize(Timer.serialize(running), 11_000);
  assert.equal(roundRunning.wasCorrupt, false);
  assert.equal(roundRunning.state.status, STATUS.RUNNING);
  assert.equal(roundRunning.state.remainingMs, running.remainingMs - 10_000);

  // Stored running state whose endTime is already in the past
  const expired = Timer.deserialize(Timer.serialize(running), 1_000 + 40 * MS_PER_MINUTE);
  assert.equal(expired.wasCorrupt, false);
  assert.equal(expired.endedWhileAway, true);
  assert.equal(expired.state.phase, PHASE.BREAK);
  assert.equal(expired.state.status, STATUS.IDLE);
  assert.equal(expired.state.completedWork, 1);

  // Corrupt JSON
  assert.equal(Timer.deserialize("{broken", 1_000).wasCorrupt, true);
  assert.equal(Timer.deserialize("", 1_000).wasCorrupt, true);

  // Tampered payloads
  const baseObj = JSON.parse(Timer.serialize(idle));
  const mutations = [
    (d) => {
      d.schemaVersion = SCHEMA_VERSION + 1;
    },
    (d) => {
      d.phase = "nap";
    },
    (d) => {
      d.status = "flying";
    },
    (d) => {
      d.remainingMs = -10;
    },
    (d) => {
      d.durationMs = 0;
    },
    (d) => {
      d.completedWork = -1;
    },
    (d) => {
      d.endTime = 12345;
    },
    (d) => {
      d.settings.workMin = 999;
    },
    (d) => {
      d.settings.autoStart = "yes";
    },
    (d) => {
      d.durationMs = 60_000;
      d.remainingMs = 60_000;
    },
  ];
  for (const mutate of mutations) {
    const copy = structuredClone(baseObj);
    mutate(copy);
    const res = Timer.deserialize(JSON.stringify(copy), 1_000);
    assert.equal(res.wasCorrupt, true);
    assert.deepEqual(res.state, Timer.createState());
  }

  // NaN in serialized string & endTime absurdly far in future
  assert.equal(
    Timer.deserialize('{"schemaVersion":1,"remainingMs":NaN}', 1_000).wasCorrupt,
    true
  );
  const runningObj = JSON.parse(Timer.serialize(running));
  runningObj.endTime = 1_000 + MAX_FUTURE_END_MS + 1;
  assert.equal(Timer.deserialize(JSON.stringify(runningObj), 1_000).wasCorrupt, true);
});

test("phaseLabel, progressFraction, and cyclePosition helpers", () => {
  assert.equal(Timer.phaseLabel(PHASE.WORK), "Work");
  assert.equal(Timer.phaseLabel(PHASE.BREAK), "Break");
  assert.equal(Timer.phaseLabel(PHASE.LONG_BREAK), "Long break");

  const startState = Timer.createState({
    workMin: 2,
    breakMin: 1,
    longBreakMin: 2,
    autoStart: false,
  });
  assert.equal(Timer.progressFraction(startState), 0);
  assert.equal(Timer.cyclePosition(startState), 0);

  const half = Timer.tick(Timer.start(startState, 0), MS_PER_MINUTE).state;
  assert.equal(Timer.progressFraction(half), 0.5);
});

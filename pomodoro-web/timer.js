/**
 * Pure Pomodoro timer state machine, validation, formatting, and serialization.
 *
 * Exposed as a classic browser global (`window.PomodoroTimer`) and via
 * `module.exports` for Node.js tests without a build step.
 *
 * Zero DOM access, zero timers, and zero implicit clock reads: every function
 * that depends on time accepts `now` (milliseconds) as a parameter.
 */
(function (rootScope) {
  "use strict";

  const PHASE = Object.freeze({
    WORK: "work",
    BREAK: "break",
    LONG_BREAK: "longBreak",
  });

  const STATUS = Object.freeze({
    IDLE: "idle",
    RUNNING: "running",
    PAUSED: "paused",
  });

  const DEFAULT_SETTINGS = Object.freeze({
    workMin: 25,
    breakMin: 5,
    longBreakMin: 10,
    autoStart: false,
  });

  const LIMITS = Object.freeze({
    WORK_MIN: 1,
    WORK_MAX: 120,
    BREAK_MIN: 1,
    BREAK_MAX: 60,
    LONG_BREAK_MIN: 1,
    LONG_BREAK_MAX: 120,
  });

  const LONG_BREAK_EVERY = 4;
  const MS_PER_SECOND = 1000;
  const SECONDS_PER_MINUTE = 60;
  const MS_PER_MINUTE = SECONDS_PER_MINUTE * MS_PER_SECOND;
  const MIN_DURATION_MS = LIMITS.WORK_MIN * MS_PER_MINUTE;
  const MAX_DURATION_MS = Math.max(LIMITS.WORK_MAX, LIMITS.LONG_BREAK_MAX) * MS_PER_MINUTE;
  const LATE_THRESHOLD_MS = 60 * MS_PER_SECOND;
  const MAX_FUTURE_END_MS = 24 * 60 * MS_PER_MINUTE;
  const MAX_INPUT_LENGTH = 16;
  const SCHEMA_VERSION = 1;

  const PHASE_LABELS = Object.freeze({
    [PHASE.WORK]: "Work",
    [PHASE.BREAK]: "Break",
    [PHASE.LONG_BREAK]: "Long break",
  });

  const INTEGER_STRING_RE = /^[+-]?\d+$/;
  const VALID_PHASES = new Set(Object.values(PHASE));
  const VALID_STATUSES = new Set(Object.values(STATUS));

  function cloneSettings(settings) {
    const base = settings || DEFAULT_SETTINGS;
    return Object.freeze({
      workMin: base.workMin,
      breakMin: base.breakMin,
      longBreakMin: base.longBreakMin,
      autoStart: Boolean(base.autoStart),
    });
  }

  function cloneState(state, overrides) {
    return Object.freeze({
      phase: overrides && "phase" in overrides ? overrides.phase : state.phase,
      status: overrides && "status" in overrides ? overrides.status : state.status,
      durationMs:
        overrides && "durationMs" in overrides ? overrides.durationMs : state.durationMs,
      remainingMs:
        overrides && "remainingMs" in overrides ? overrides.remainingMs : state.remainingMs,
      endTime: overrides && "endTime" in overrides ? overrides.endTime : state.endTime,
      completedWork:
        overrides && "completedWork" in overrides ? overrides.completedWork : state.completedWork,
      completedBreaks:
        overrides && "completedBreaks" in overrides
          ? overrides.completedBreaks
          : state.completedBreaks,
      settings: cloneSettings(
        overrides && "settings" in overrides ? overrides.settings : state.settings
      ),
    });
  }

  function durationForPhase(phase, settings) {
    if (phase === PHASE.WORK) {
      return settings.workMin * MS_PER_MINUTE;
    }
    if (phase === PHASE.BREAK) {
      return settings.breakMin * MS_PER_MINUTE;
    }
    return settings.longBreakMin * MS_PER_MINUTE;
  }

  /**
   * Clamp remaining milliseconds to `[0, durationMs]`.
   * Clamping the upper bound protects against backward system clock changes.
   */
  function clampRemaining(endTime, now, durationMs) {
    const raw = endTime - now;
    if (raw <= 0) {
      return 0;
    }
    if (raw >= durationMs) {
      return durationMs;
    }
    return raw;
  }

  function createState(settings) {
    const resolved = cloneSettings(settings || DEFAULT_SETTINGS);
    const durationMs = durationForPhase(PHASE.WORK, resolved);
    return Object.freeze({
      phase: PHASE.WORK,
      status: STATUS.IDLE,
      durationMs,
      remainingMs: durationMs,
      endTime: null,
      completedWork: 0,
      completedBreaks: 0,
      settings: resolved,
    });
  }

  /**
   * Start or resume the countdown from `now`.
   * Why timestamp-based: storing `endTime = now + remainingMs` prevents drift
   * from browser interval throttling in background tabs or CPU spikes.
   */
  function start(state, now) {
    if (state.status === STATUS.RUNNING) {
      return state;
    }
    return cloneState(state, {
      status: STATUS.RUNNING,
      endTime: now + state.remainingMs,
    });
  }

  function pause(state, now) {
    if (state.status !== STATUS.RUNNING || state.endTime === null) {
      return state;
    }
    const remainingMs = clampRemaining(state.endTime, now, state.durationMs);
    return cloneState(state, {
      status: STATUS.PAUSED,
      remainingMs,
      endTime: null,
    });
  }

  function toggle(state, now) {
    if (state.status === STATUS.RUNNING) {
      return pause(state, now);
    }
    return start(state, now);
  }

  function stop(state) {
    return cloneState(state, {
      status: STATUS.IDLE,
      remainingMs: state.durationMs,
      endTime: null,
    });
  }

  /**
   * Reset back to Work / Idle with cycle counters at 0.
   * Defaults to factory settings when `settings` is omitted; callers may pass
   * `state.settings` to preserve customized durations.
   */
  function reset(settings) {
    return createState(settings);
  }

  function nextPhase(state) {
    let completedWork = state.completedWork;
    let completedBreaks = state.completedBreaks;
    let upcoming;

    if (state.phase === PHASE.WORK) {
      completedWork += 1;
      upcoming = completedWork % LONG_BREAK_EVERY === 0 ? PHASE.LONG_BREAK : PHASE.BREAK;
    } else {
      completedBreaks += 1;
      upcoming = PHASE.WORK;
    }

    const nextDurationMs = durationForPhase(upcoming, state.settings);
    return cloneState(state, {
      phase: upcoming,
      status: STATUS.IDLE,
      durationMs: nextDurationMs,
      remainingMs: nextDurationMs,
      endTime: null,
      completedWork,
      completedBreaks,
    });
  }

  /**
   * Compute timer progress at `now` without mutating `state`.
   *
   * Why advance at most one phase:
   * If the browser tab was frozen or the laptop slept for hours, fast-forwarding
   * through multiple cycles would distort counters and surprise the user.
   *
   * Why anchor auto-start to `state.endTime`:
   * Using `state.endTime + nextDurationMs` instead of `now + nextDurationMs`
   * keeps multi-session timing exact without accumulating polling jitter.
   */
  function tick(state, now) {
    if (state.status !== STATUS.RUNNING || state.endTime === null) {
      return {
        state,
        sessionEnded: false,
        endedPhase: null,
        lateMs: 0,
      };
    }

    const remainingMs = clampRemaining(state.endTime, now, state.durationMs);
    if (remainingMs > 0) {
      return {
        state: cloneState(state, { remainingMs }),
        sessionEnded: false,
        endedPhase: null,
        lateMs: 0,
      };
    }

    const endedPhase = state.phase;
    const lateMs = Math.max(0, now - state.endTime);
    const advanced = nextPhase(state);

    let nextState = advanced;
    if (state.settings.autoStart && lateMs < LATE_THRESHOLD_MS) {
      const nextEndTime = state.endTime + advanced.durationMs;
      const nextRemainingMs = clampRemaining(nextEndTime, now, advanced.durationMs);
      nextState = cloneState(advanced, {
        status: STATUS.RUNNING,
        remainingMs: nextRemainingMs,
        endTime: nextEndTime,
      });
    }

    return {
      state: nextState,
      sessionEnded: true,
      endedPhase,
      lateMs,
    };
  }

  /**
   * Apply validated settings to `state`.
   * Rejected while `running`. While `idle`, updates the active duration
   * immediately. While `paused`, stores new settings for the NEXT session only.
   */
  function applySettings(state, settings) {
    if (state.status === STATUS.RUNNING) {
      throw new Error("Cannot apply settings while the timer is running.");
    }
    const resolved = cloneSettings(settings);
    if (state.status === STATUS.PAUSED) {
      return cloneState(state, { settings: resolved });
    }
    const durationMs = durationForPhase(state.phase, resolved);
    return cloneState(state, {
      durationMs,
      remainingMs: durationMs,
      settings: resolved,
    });
  }

  function validateIntField(value, min, max) {
    if (value === null || value === undefined) {
      return { value: null, error: "Enter a whole number." };
    }
    if (typeof value === "boolean") {
      return { value: null, error: "Enter a whole number." };
    }

    let parsed;
    if (typeof value === "number") {
      if (!Number.isFinite(value) || !Number.isInteger(value)) {
        return { value: null, error: "Enter a whole number without decimals." };
      }
      parsed = value;
    } else if (typeof value === "string") {
      if (value.length > MAX_INPUT_LENGTH) {
        return { value: null, error: "Value is too long." };
      }
      const trimmed = value.trim();
      if (trimmed.length === 0) {
        return { value: null, error: "This field is required." };
      }
      // Reject decimals, text, and exponent notation such as "1e1".
      if (!INTEGER_STRING_RE.test(trimmed)) {
        return { value: null, error: "Enter digits only (no decimals or exponents)." };
      }
      parsed = Number(trimmed);
    } else {
      return { value: null, error: "Enter a whole number." };
    }

    if (parsed < min || parsed > max) {
      return { value: null, error: `Must be between ${min} and ${max}.` };
    }
    return { value: parsed, error: null };
  }

  function validateSettings(raw, status = STATUS.IDLE) {
    if (status === STATUS.RUNNING) {
      return {
        valid: false,
        settings: null,
        errors: { _form: "Pause or stop the timer before changing settings." },
      };
    }

    if (!raw || typeof raw !== "object") {
      return {
        valid: false,
        settings: null,
        errors: { _form: "Invalid settings input." },
      };
    }

    const errors = {};
    const work = validateIntField(raw.workMin, LIMITS.WORK_MIN, LIMITS.WORK_MAX);
    if (work.error !== null) {
      errors.workMin = work.error;
    }

    const brk = validateIntField(raw.breakMin, LIMITS.BREAK_MIN, LIMITS.BREAK_MAX);
    if (brk.error !== null) {
      errors.breakMin = brk.error;
    }

    const longBrk = validateIntField(
      raw.longBreakMin,
      LIMITS.LONG_BREAK_MIN,
      LIMITS.LONG_BREAK_MAX
    );
    if (longBrk.error !== null) {
      errors.longBreakMin = longBrk.error;
    }

    if (Object.keys(errors).length > 0) {
      return { valid: false, settings: null, errors };
    }

    return {
      valid: true,
      settings: Object.freeze({
        workMin: work.value,
        breakMin: brk.value,
        longBreakMin: longBrk.value,
        autoStart: Boolean(raw.autoStart),
      }),
      errors: {},
    };
  }

  /**
   * Format milliseconds as `MM:SS`, rounding up so `00:00` shows only at 0 ms.
   */
  function formatTime(ms) {
    if (typeof ms !== "number" || !Number.isFinite(ms) || ms <= 0) {
      return "00:00";
    }
    const totalSeconds = Math.ceil(ms / MS_PER_SECOND);
    const minutes = Math.floor(totalSeconds / SECONDS_PER_MINUTE);
    const seconds = totalSeconds % SECONDS_PER_MINUTE;
    const minStr = String(minutes).padStart(2, "0");
    const secStr = String(seconds).padStart(2, "0");
    return `${minStr}:${secStr}`;
  }

  function phaseLabel(phase) {
    return PHASE_LABELS[phase] || PHASE_LABELS[PHASE.WORK];
  }

  function progressFraction(state) {
    if (!state || state.durationMs <= 0) {
      return 0;
    }
    const elapsed = state.durationMs - state.remainingMs;
    const fraction = elapsed / state.durationMs;
    if (fraction <= 0) {
      return 0;
    }
    if (fraction >= 1) {
      return 1;
    }
    return fraction;
  }

  function cyclePosition(state) {
    if (state.phase === PHASE.LONG_BREAK) {
      return LONG_BREAK_EVERY;
    }
    return state.completedWork % LONG_BREAK_EVERY;
  }

  function serialize(state) {
    return JSON.stringify({
      schemaVersion: SCHEMA_VERSION,
      phase: state.phase,
      status: state.status,
      durationMs: state.durationMs,
      remainingMs: state.remainingMs,
      endTime: state.endTime,
      completedWork: state.completedWork,
      completedBreaks: state.completedBreaks,
      settings: {
        workMin: state.settings.workMin,
        breakMin: state.settings.breakMin,
        longBreakMin: state.settings.longBreakMin,
        autoStart: state.settings.autoStart,
      },
    });
  }

  function isFiniteInt(value) {
    return typeof value === "number" && Number.isFinite(value) && Number.isInteger(value);
  }

  function deserialize(text, now) {
    const fallback = {
      state: createState(),
      wasCorrupt: true,
      endedWhileAway: false,
    };

    if (typeof text !== "string" || text.trim().length === 0) {
      return fallback;
    }

    let data;
    try {
      data = JSON.parse(text);
    } catch (_err) {
      return fallback;
    }

    if (!data || typeof data !== "object" || Array.isArray(data)) {
      return fallback;
    }
    if (data.schemaVersion !== SCHEMA_VERSION) {
      return fallback;
    }
    if (!VALID_PHASES.has(data.phase) || !VALID_STATUSES.has(data.status)) {
      return fallback;
    }
    if (!data.settings || typeof data.settings !== "object" || typeof data.settings.autoStart !== "boolean") {
      return fallback;
    }

    const validated = validateSettings(data.settings);
    if (!validated.valid || !validated.settings) {
      return fallback;
    }
    const settings = validated.settings;

    if (
      !isFiniteInt(data.durationMs) ||
      !isFiniteInt(data.remainingMs) ||
      !isFiniteInt(data.completedWork) ||
      !isFiniteInt(data.completedBreaks)
    ) {
      return fallback;
    }

    if (data.durationMs < MIN_DURATION_MS || data.durationMs > MAX_DURATION_MS) {
      return fallback;
    }
    if (data.remainingMs < 0 || data.remainingMs > data.durationMs) {
      return fallback;
    }
    if (data.completedWork < 0 || data.completedBreaks < 0) {
      return fallback;
    }

    if (data.status === STATUS.RUNNING) {
      if (!isFiniteInt(data.endTime)) {
        return fallback;
      }
      if (data.endTime - now > MAX_FUTURE_END_MS) {
        return fallback;
      }

      const runningState = Object.freeze({
        phase: data.phase,
        status: STATUS.RUNNING,
        durationMs: data.durationMs,
        remainingMs: data.remainingMs,
        endTime: data.endTime,
        completedWork: data.completedWork,
        completedBreaks: data.completedBreaks,
        settings,
      });

      if (data.endTime <= now) {
        return {
          state: nextPhase(runningState),
          wasCorrupt: false,
          endedWhileAway: true,
        };
      }

      return {
        state: cloneState(runningState, {
          remainingMs: clampRemaining(data.endTime, now, data.durationMs),
        }),
        wasCorrupt: false,
        endedWhileAway: false,
      };
    }

    if (data.endTime !== null) {
      return fallback;
    }

    if (data.status === STATUS.IDLE) {
      const expectedDuration = durationForPhase(data.phase, settings);
      if (data.durationMs !== expectedDuration || data.remainingMs !== data.durationMs) {
        return fallback;
      }
    }

    return {
      state: Object.freeze({
        phase: data.phase,
        status: data.status,
        durationMs: data.durationMs,
        remainingMs: data.remainingMs,
        endTime: null,
        completedWork: data.completedWork,
        completedBreaks: data.completedBreaks,
        settings,
      }),
      wasCorrupt: false,
      endedWhileAway: false,
    };
  }

  const api = Object.freeze({
    PHASE,
    STATUS,
    DEFAULT_SETTINGS,
    LIMITS,
    LONG_BREAK_EVERY,
    MS_PER_SECOND,
    MS_PER_MINUTE,
    LATE_THRESHOLD_MS,
    MAX_FUTURE_END_MS,
    SCHEMA_VERSION,
    durationForPhase,
    createState,
    start,
    pause,
    toggle,
    stop,
    reset,
    nextPhase,
    tick,
    applySettings,
    validateSettings,
    formatTime,
    phaseLabel,
    progressFraction,
    cyclePosition,
    serialize,
    deserialize,
  });

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (rootScope) {
    rootScope.PomodoroTimer = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this);

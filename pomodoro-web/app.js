(function () {
  "use strict";

  const Timer = window.PomodoroTimer;

  const STORAGE_KEY = "pomodoro_clock_v1";
  const PREFS_STORAGE_KEY = "pomodoro_prefs_v1";
  const TICK_INTERVAL_MS = 250;
  const CLOCK_DRIFT_RESYNC_MS = 2000;
  const DEFAULT_VOLUME = 0.35;
  const CHIME_ATTACK_S = 0.02;
  const CHIME_TONE_DURATION_S = 0.32;
  const CHIME_GAP_S = 0.05;
  const WORK_CHIME_FREQS = [660, 880];
  const BREAK_CHIME_FREQS = [880, 660];

  const APP_TITLE = "Pomodoro Clock";
  const PHASE_ICONS = Object.freeze({
    [Timer.PHASE.WORK]: "●",
    [Timer.PHASE.BREAK]: "◆",
    [Timer.PHASE.LONG_BREAK]: "★",
  });

  const MESSAGES = Object.freeze({
    READY: "Ready to focus.",
    WORK_COMPLETE: "Work session complete. Time for a break!",
    LONG_BREAK_STARTED: "Work session complete. Enjoy a long break!",
    BREAK_COMPLETE: "Break is over. Time to focus!",
    LONG_BREAK_COMPLETE: "Long break complete. Ready for a new cycle!",
    AWAY: "A session ended while you were away.",
    STORAGE_UNAVAILABLE: "Local storage is unavailable; progress will not persist across reloads.",
    STORAGE_CORRUPT: "Saved timer data was unreadable and has been reset to defaults.",
    AUDIO_UNAVAILABLE: "Web Audio is blocked or unsupported; timer will continue silently.",
    NOTIFY_UNSUPPORTED: "Notifications are not supported in this browser.",
    NOTIFY_DENIED: "Notifications are blocked by browser permissions.",
    NOTIFY_GRANTED: "Desktop notifications enabled (sent when tab is hidden).",
    NOTIFY_PROMPT: "Click to allow notifications when a session ends.",
    SETTINGS_APPLIED: "Settings applied.",
    TAB_SYNCED: "Timer updated from another tab.",
  });

  // Anchor `performance.now()` to epoch ms so in-session ticks use high-resolution
  // monotonic timing while persisted timestamps stay comparable across reloads.
  let epochAnchorMs = Date.now() - performance.now();

  function getNowMs() {
    const perfNow = epochAnchorMs + performance.now();
    const wallNow = Date.now();
    // Re-anchor if the system slept or the wall clock jumped noticeably.
    if (Math.abs(wallNow - perfNow) > CLOCK_DRIFT_RESYNC_MS) {
      epochAnchorMs = wallNow - performance.now();
      return wallNow;
    }
    return Math.round(perfNow);
  }

  const dom = {
    body: document.body,
    noticeBanner: document.getElementById("notice-banner"),
    phaseIcon: document.getElementById("phase-icon"),
    phaseLabel: document.getElementById("phase-label"),
    ringProgress: document.getElementById("progress-ring-bar"),
    timerDisplay: document.getElementById("timer-display"),
    sessionSummary: document.getElementById("session-summary"),
    cycleDots: Array.from(document.querySelectorAll("#cycle-dots .cycle-dot")),
    statusAnnouncer: document.getElementById("status-announcer"),
    toggleBtn: document.getElementById("toggle-btn"),
    stopBtn: document.getElementById("stop-btn"),
    resetBtn: document.getElementById("reset-btn"),
    resetConfirm: document.getElementById("reset-confirm"),
    confirmResetBtn: document.getElementById("confirm-reset-btn"),
    cancelResetBtn: document.getElementById("cancel-reset-btn"),
    settingsForm: document.getElementById("settings-form"),
    workInput: document.getElementById("work-min-input"),
    breakInput: document.getElementById("break-min-input"),
    longBreakInput: document.getElementById("long-break-min-input"),
    workError: document.getElementById("work-min-error"),
    breakError: document.getElementById("break-min-error"),
    longBreakError: document.getElementById("long-break-min-error"),
    formError: document.getElementById("form-error"),
    applySettingsBtn: document.getElementById("apply-settings-btn"),
    autoStartInput: document.getElementById("auto-start-input"),
    announceMinutesInput: document.getElementById("announce-minutes-input"),
    muteInput: document.getElementById("mute-input"),
    volumeInput: document.getElementById("volume-input"),
    testSoundBtn: document.getElementById("test-sound-btn"),
    notifyBtn: document.getElementById("notify-btn"),
    notifyStatus: document.getElementById("notify-status"),
  };

  let appState = Timer.createState();
  let prefs = {
    muted: false,
    volume: DEFAULT_VOLUME,
    announceMinutes: false,
  };
  let statusMessage = MESSAGES.READY;
  let noticeMessage = "";
  let intervalId = null;
  let audioCtx = null;
  let audioNoticeShown = false;
  let storageNoticeShown = false;
  let lastAnnouncedMinute = null;
  let resetConfirmOpen = false;

  function showNotice(msg) {
    noticeMessage = msg;
    if (!msg) {
      dom.noticeBanner.hidden = true;
      dom.noticeBanner.textContent = "";
      return;
    }
    dom.noticeBanner.textContent = msg;
    dom.noticeBanner.hidden = false;
  }

  function safeStorageGet(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (_err) {
      if (!storageNoticeShown) {
        storageNoticeShown = true;
        showNotice(MESSAGES.STORAGE_UNAVAILABLE);
      }
      return null;
    }
  }

  function safeStorageSet(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (_err) {
      if (!storageNoticeShown) {
        storageNoticeShown = true;
        showNotice(MESSAGES.STORAGE_UNAVAILABLE);
      }
    }
  }

  function saveState() {
    safeStorageSet(STORAGE_KEY, Timer.serialize(appState));
  }

  function savePrefs() {
    safeStorageSet(PREFS_STORAGE_KEY, JSON.stringify(prefs));
  }

  function loadPrefs() {
    const raw = safeStorageGet(PREFS_STORAGE_KEY);
    if (!raw) {
      return;
    }
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") {
        if (typeof parsed.muted === "boolean") {
          prefs.muted = parsed.muted;
        }
        if (
          typeof parsed.volume === "number" &&
          Number.isFinite(parsed.volume) &&
          parsed.volume >= 0 &&
          parsed.volume <= 1
        ) {
          prefs.volume = parsed.volume;
        }
        if (typeof parsed.announceMinutes === "boolean") {
          prefs.announceMinutes = parsed.announceMinutes;
        }
      }
    } catch (_err) {
      // Ignore corrupt UI preferences and keep defaults.
    }
  }

  function loadInitialState() {
    loadPrefs();
    const raw = safeStorageGet(STORAGE_KEY);
    if (!raw) {
      return;
    }
    const restored = Timer.deserialize(raw, getNowMs());
    appState = restored.state;
    if (restored.wasCorrupt) {
      showNotice(MESSAGES.STORAGE_CORRUPT);
      saveState();
      return;
    }
    if (restored.endedWhileAway) {
      statusMessage = MESSAGES.AWAY;
      saveState();
    }
  }

  /**
   * Create or resume the Web Audio API context strictly inside a user gesture
   * (Start/Resume or Test sound click) so browser autoplay policies permit chimes.
   */
  function unlockAudio() {
    const AudioCtor = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtor) {
      if (!audioNoticeShown) {
        audioNoticeShown = true;
        showNotice(MESSAGES.AUDIO_UNAVAILABLE);
      }
      return null;
    }
    try {
      if (!audioCtx) {
        audioCtx = new AudioCtor();
      }
      if (audioCtx.state === "suspended") {
        audioCtx.resume().catch(() => {
          if (!audioNoticeShown) {
            audioNoticeShown = true;
            showNotice(MESSAGES.AUDIO_UNAVAILABLE);
          }
        });
      }
      return audioCtx;
    } catch (_err) {
      if (!audioNoticeShown) {
        audioNoticeShown = true;
        showNotice(MESSAGES.AUDIO_UNAVAILABLE);
      }
      return null;
    }
  }

  function playChime(endedPhase) {
    if (prefs.muted || prefs.volume <= 0) {
      return;
    }
    const ctx = unlockAudio();
    if (!ctx) {
      return;
    }
    try {
      const freqs = endedPhase === Timer.PHASE.WORK ? WORK_CHIME_FREQS : BREAK_CHIME_FREQS;
      const peakGain = Math.min(0.45, prefs.volume * 0.45);
      const baseTime = ctx.currentTime + 0.01;

      freqs.forEach((freq, idx) => {
        const startTime = baseTime + idx * (CHIME_TONE_DURATION_S + CHIME_GAP_S);
        const endTime = startTime + CHIME_TONE_DURATION_S;
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();

        osc.type = "sine";
        osc.frequency.setValueAtTime(freq, startTime);

        gain.gain.setValueAtTime(0.0001, startTime);
        gain.gain.linearRampToValueAtTime(peakGain, startTime + CHIME_ATTACK_S);
        gain.gain.exponentialRampToValueAtTime(0.0001, endTime);

        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(startTime);
        osc.stop(endTime + 0.02);
      });
    } catch (_err) {
      if (!audioNoticeShown) {
        audioNoticeShown = true;
        showNotice(MESSAGES.AUDIO_UNAVAILABLE);
      }
    }
  }

  function updateNotificationStatus() {
    if (!("Notification" in window)) {
      dom.notifyBtn.disabled = true;
      dom.notifyStatus.textContent = MESSAGES.NOTIFY_UNSUPPORTED;
      return;
    }
    if (Notification.permission === "granted") {
      dom.notifyBtn.disabled = true;
      dom.notifyStatus.textContent = MESSAGES.NOTIFY_GRANTED;
    } else if (Notification.permission === "denied") {
      dom.notifyBtn.disabled = true;
      dom.notifyStatus.textContent = MESSAGES.NOTIFY_DENIED;
    } else {
      dom.notifyBtn.disabled = false;
      dom.notifyStatus.textContent = MESSAGES.NOTIFY_PROMPT;
    }
  }

  function maybeNotifySessionEnd(message) {
    if (!("Notification" in window)) {
      return;
    }
    if (Notification.permission === "granted" && document.hidden) {
      try {
        new Notification(APP_TITLE, { body: message });
      } catch (_err) {
        // Ignore platform notification constructor failures.
      }
    }
  }

  function updateControls(state) {
    const isIdle = state.status === Timer.STATUS.IDLE;
    const isRunning = state.status === Timer.STATUS.RUNNING;

    if (isIdle) {
      dom.toggleBtn.textContent = "Start";
      dom.stopBtn.disabled = true;
    } else if (isRunning) {
      dom.toggleBtn.textContent = "Pause";
      dom.stopBtn.disabled = false;
    } else {
      dom.toggleBtn.textContent = "Resume";
      dom.stopBtn.disabled = false;
    }

    dom.resetBtn.disabled = false;

    const lockSettings = !isIdle;
    dom.workInput.disabled = lockSettings;
    dom.breakInput.disabled = lockSettings;
    dom.longBreakInput.disabled = lockSettings;
    dom.applySettingsBtn.disabled = lockSettings;
    dom.autoStartInput.disabled = lockSettings;
  }

  function clearFieldErrors() {
    dom.workError.textContent = "";
    dom.breakError.textContent = "";
    dom.longBreakError.textContent = "";
    dom.formError.textContent = "";
    dom.workInput.removeAttribute("aria-invalid");
    dom.breakInput.removeAttribute("aria-invalid");
    dom.longBreakInput.removeAttribute("aria-invalid");
  }

  function renderFieldErrors(errors) {
    clearFieldErrors();
    if (errors.workMin) {
      dom.workError.textContent = errors.workMin;
      dom.workInput.setAttribute("aria-invalid", "true");
    }
    if (errors.breakMin) {
      dom.breakError.textContent = errors.breakMin;
      dom.breakInput.setAttribute("aria-invalid", "true");
    }
    if (errors.longBreakMin) {
      dom.longBreakError.textContent = errors.longBreakMin;
      dom.longBreakInput.setAttribute("aria-invalid", "true");
    }
    if (errors._form) {
      dom.formError.textContent = errors._form;
    }
  }

  function render(state) {
    dom.body.setAttribute("data-phase", state.phase);
    dom.phaseIcon.textContent = PHASE_ICONS[state.phase] || "●";
    dom.phaseLabel.textContent = Timer.phaseLabel(state.phase);

    const formatted = Timer.formatTime(state.remainingMs);
    dom.timerDisplay.textContent = formatted;
    dom.ringProgress.style.setProperty("--progress", String(Timer.progressFraction(state)));

    if (state.phase === Timer.PHASE.WORK) {
      dom.sessionSummary.textContent = `Work session ${state.completedWork + 1} · Completed: ${state.completedWork}`;
    } else {
      dom.sessionSummary.textContent = `${Timer.phaseLabel(state.phase)} · Completed: ${state.completedWork}`;
    }

    const filled = Timer.cyclePosition(state);
    dom.cycleDots.forEach((dot, idx) => {
      dot.classList.toggle("is-filled", idx < filled);
    });

    dom.statusAnnouncer.textContent = statusMessage;
    dom.resetConfirm.hidden = !resetConfirmOpen;
    updateControls(state);

    if (state.status === Timer.STATUS.IDLE) {
      document.title = APP_TITLE;
    } else {
      document.title = `${formatted} ${Timer.phaseLabel(state.phase)}`;
    }

    dom.autoStartInput.checked = state.settings.autoStart;
    dom.announceMinutesInput.checked = prefs.announceMinutes;
    dom.muteInput.checked = prefs.muted;
    dom.volumeInput.value = String(prefs.volume);
  }

  function syncSettingsInputs(state) {
    dom.workInput.value = String(state.settings.workMin);
    dom.breakInput.value = String(state.settings.breakMin);
    dom.longBreakInput.value = String(state.settings.longBreakMin);
  }

  function startTickLoop() {
    if (intervalId !== null) {
      return;
    }
    intervalId = window.setInterval(onTick, TICK_INTERVAL_MS);
  }

  function stopTickLoop() {
    if (intervalId !== null) {
      window.clearInterval(intervalId);
      intervalId = null;
    }
  }

  function syncTickLoop() {
    if (appState.status === Timer.STATUS.RUNNING) {
      startTickLoop();
    } else {
      stopTickLoop();
    }
  }

  function handleSessionEnd(endedPhase, nextPhase, lateMs) {
    lastAnnouncedMinute = null;
    if (lateMs >= Timer.LATE_THRESHOLD_MS) {
      statusMessage = MESSAGES.AWAY;
      return;
    }

    let message;
    if (endedPhase === Timer.PHASE.WORK) {
      message =
        nextPhase === Timer.PHASE.LONG_BREAK
          ? MESSAGES.LONG_BREAK_STARTED
          : MESSAGES.WORK_COMPLETE;
    } else if (endedPhase === Timer.PHASE.LONG_BREAK) {
      message = MESSAGES.LONG_BREAK_COMPLETE;
    } else {
      message = MESSAGES.BREAK_COMPLETE;
    }

    statusMessage = message;
    playChime(endedPhase);
    maybeNotifySessionEnd(message);
  }

  function maybeAnnounceMinute(state) {
    if (!prefs.announceMinutes || state.status !== Timer.STATUS.RUNNING) {
      return;
    }
    const wholeMinutes = Math.ceil(state.remainingMs / Timer.MS_PER_MINUTE);
    if (
      wholeMinutes > 0 &&
      wholeMinutes !== lastAnnouncedMinute &&
      state.remainingMs % Timer.MS_PER_MINUTE < TICK_INTERVAL_MS * 2
    ) {
      lastAnnouncedMinute = wholeMinutes;
      statusMessage = `${wholeMinutes} ${wholeMinutes === 1 ? "minute" : "minutes"} remaining.`;
    }
  }

  function onTick() {
    if (appState.status !== Timer.STATUS.RUNNING) {
      stopTickLoop();
      return;
    }
    const result = Timer.tick(appState, getNowMs());
    appState = result.state;

    if (result.sessionEnded) {
      handleSessionEnd(result.endedPhase, result.state.phase, result.lateMs);
      saveState();
      syncTickLoop();
    } else {
      maybeAnnounceMinute(appState);
    }

    render(appState);
  }

  function handleToggle() {
    unlockAudio();
    resetConfirmOpen = false;
    appState = Timer.toggle(appState, getNowMs());
    if (appState.status === Timer.STATUS.RUNNING) {
      const minutes = Math.ceil(appState.remainingMs / Timer.MS_PER_MINUTE);
      statusMessage = `${Timer.phaseLabel(appState.phase)} started, ${minutes} ${
        minutes === 1 ? "minute" : "minutes"
      }.`;
      lastAnnouncedMinute = minutes;
    } else {
      statusMessage = `${Timer.phaseLabel(appState.phase)} paused.`;
    }
    syncTickLoop();
    saveState();
    render(appState);
  }

  function handleStop() {
    resetConfirmOpen = false;
    appState = Timer.stop(appState);
    lastAnnouncedMinute = null;
    statusMessage = MESSAGES.READY;
    syncTickLoop();
    saveState();
    render(appState);
  }

  function performReset() {
    resetConfirmOpen = false;
    appState = Timer.reset(appState.settings);
    lastAnnouncedMinute = null;
    statusMessage = MESSAGES.READY;
    syncTickLoop();
    saveState();
    syncSettingsInputs(appState);
    render(appState);
  }

  function handleResetClick() {
    const inProgress =
      appState.status !== Timer.STATUS.IDLE ||
      appState.completedWork > 0 ||
      appState.completedBreaks > 0;
    if (inProgress) {
      resetConfirmOpen = true;
      render(appState);
      dom.cancelResetBtn.focus();
    } else {
      performReset();
    }
  }

  function readRawInput(inputEl) {
    if (inputEl.validity && inputEl.validity.badInput) {
      return "invalid";
    }
    return inputEl.value;
  }

  function handleSettingsSubmit(event) {
    event.preventDefault();
    const result = Timer.validateSettings(
      {
        workMin: readRawInput(dom.workInput),
        breakMin: readRawInput(dom.breakInput),
        longBreakMin: readRawInput(dom.longBreakInput),
        autoStart: dom.autoStartInput.checked,
      },
      appState.status
    );

    if (!result.valid || !result.settings) {
      renderFieldErrors(result.errors);
      return;
    }

    clearFieldErrors();
    appState = Timer.applySettings(appState, result.settings);
    statusMessage = MESSAGES.SETTINGS_APPLIED;
    saveState();
    syncSettingsInputs(appState);
    render(appState);
  }

  function bindEvents() {
    dom.toggleBtn.addEventListener("click", handleToggle);
    dom.stopBtn.addEventListener("click", handleStop);
    dom.resetBtn.addEventListener("click", handleResetClick);
    dom.confirmResetBtn.addEventListener("click", performReset);
    dom.cancelResetBtn.addEventListener("click", () => {
      resetConfirmOpen = false;
      render(appState);
      dom.resetBtn.focus();
    });

    dom.settingsForm.addEventListener("submit", handleSettingsSubmit);

    dom.autoStartInput.addEventListener("change", () => {
      if (appState.status !== Timer.STATUS.IDLE) {
        return;
      }
      const nextSettings = { ...appState.settings, autoStart: dom.autoStartInput.checked };
      appState = Timer.applySettings(appState, nextSettings);
      saveState();
      render(appState);
    });

    dom.announceMinutesInput.addEventListener("change", () => {
      prefs.announceMinutes = dom.announceMinutesInput.checked;
      savePrefs();
    });

    dom.muteInput.addEventListener("change", () => {
      prefs.muted = dom.muteInput.checked;
      savePrefs();
    });

    dom.volumeInput.addEventListener("input", () => {
      const parsed = Number(dom.volumeInput.value);
      if (Number.isFinite(parsed)) {
        prefs.volume = Math.max(0, Math.min(1, parsed));
        savePrefs();
      }
    });

    dom.testSoundBtn.addEventListener("click", () => {
      unlockAudio();
      playChime(Timer.PHASE.WORK);
    });

    dom.notifyBtn.addEventListener("click", () => {
      if (!("Notification" in window)) {
        updateNotificationStatus();
        return;
      }
      Notification.requestPermission()
        .then(() => {
          updateNotificationStatus();
        })
        .catch(() => {
          updateNotificationStatus();
        });
    });

    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && appState.status === Timer.STATUS.RUNNING) {
        onTick();
      }
    });

    document.addEventListener("keydown", (event) => {
      if (event.code === "Escape" && resetConfirmOpen) {
        resetConfirmOpen = false;
        render(appState);
        return;
      }
      if (event.code !== "Space") {
        return;
      }
      const target = event.target;
      const isInteractive =
        target instanceof HTMLElement &&
        (target.tagName === "BUTTON" ||
          target.tagName === "INPUT" ||
          target.tagName === "SELECT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "A" ||
          target.isContentEditable);
      if (isInteractive) {
        return;
      }
      event.preventDefault();
      handleToggle();
    });

    // Multi-tab synchronization: adopt state written by another tab and show a short notice.
    window.addEventListener("storage", (event) => {
      if (event.key !== STORAGE_KEY || !event.newValue) {
        return;
      }
      const synced = Timer.deserialize(event.newValue, getNowMs());
      if (!synced.wasCorrupt) {
        appState = synced.state;
        syncTickLoop();
        showNotice(MESSAGES.TAB_SYNCED);
        syncSettingsInputs(appState);
        render(appState);
      }
    });
  }

  function init() {
    loadInitialState();
    updateNotificationStatus();
    bindEvents();
    syncTickLoop();
    syncSettingsInputs(appState);
    render(appState);
    if (noticeMessage) {
      showNotice(noticeMessage);
    }
  }

  init();
})();

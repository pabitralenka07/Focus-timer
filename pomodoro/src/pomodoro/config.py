"""Centralized constants, limits, themes, and user-facing strings."""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Timer defaults & limits (no magic numbers in logic)
# ---------------------------------------------------------------------------
DEFAULT_WORK_MIN: int = 25
DEFAULT_BREAK_MIN: int = 5
DEFAULT_LONG_BREAK_MIN: int = 10
DEFAULT_AUTO_START: bool = False

MIN_WORK_MIN: int = 1
MAX_WORK_MIN: int = 120
MIN_BREAK_MIN: int = 1
MAX_BREAK_MIN: int = 60
MIN_LONG_BREAK_MIN: int = 1
MAX_LONG_BREAK_MIN: int = 120

LONG_BREAK_EVERY: int = 4

MS_PER_SECOND: int = 1_000
SECONDS_PER_MINUTE: int = 60
MS_PER_MINUTE: int = SECONDS_PER_MINUTE * MS_PER_SECOND

MAX_DURATION_MS: int = max(MAX_WORK_MIN, MAX_LONG_BREAK_MIN) * MS_PER_MINUTE
MIN_DURATION_MS: int = min(MIN_WORK_MIN, MIN_BREAK_MIN, MIN_LONG_BREAK_MIN) * MS_PER_MINUTE

# ---------------------------------------------------------------------------
# Timing, scheduling & validation thresholds
# ---------------------------------------------------------------------------
TICK_INTERVAL_MS: int = 250
LATE_THRESHOLD_MS: int = 60_000
MAX_FUTURE_END_MS: int = 24 * 60 * 60 * 1_000
MAX_SETTING_STR_LEN: int = 16
TOP_MOST_FLASH_MS: int = 150

# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------
SCHEMA_VERSION: int = 1
APP_NAME: str = "pomodoro"
STATE_FILENAME: str = "state.json"
CORRUPT_STATE_FILENAME: str = "state.json.corrupt"
LOCK_FILENAME: str = "state.lock"

# ---------------------------------------------------------------------------
# Audio synthesis & playback
# ---------------------------------------------------------------------------
AUDIO_SAMPLE_RATE: int = 44_100
CHIME_DURATION_S: float = 0.8
CHIME_TONE_S: float = 0.4
CHIME_RAMP_S: float = 0.025
CHIME_COOLDOWN_MS: int = 1_000
DEFAULT_VOLUME: float = 0.35
MAX_PEAK_AMPLITUDE: float = 0.6
PCM_16_MAX: int = 32_767
WORK_CHIME_FREQS: tuple[float, float] = (660.0, 880.0)
BREAK_CHIME_FREQS: tuple[float, float] = (880.0, 660.0)
LINUX_AUDIO_PLAYERS: tuple[str, ...] = ("paplay", "pw-play", "aplay")
NOTIFY_TIMEOUT_S: float = 3.0

# ---------------------------------------------------------------------------
# UI dimensions, fonts & WCAG AA verified phase color themes
# ---------------------------------------------------------------------------
WINDOW_MIN_WIDTH: int = 480
WINDOW_MIN_HEIGHT: int = 620
FONT_TIMER_FAMILY: str = "TkFixedFont"
FONT_TIMER_SIZE: int = 52
PROGRESS_BAR_HEIGHT: int = 14
CYCLE_DOT_RADIUS: int = 9
CYCLE_DOT_GAP: int = 26

# Every foreground/accent color below has >= 4.5:1 contrast against white (#FFFFFF)
# and surface backgrounds, verified for WCAG AA readability.
PHASE_THEMES: dict[str, dict[str, str]] = {
    "work": {
        "bg": "#FFF8F6",
        "surface": "#FFFFFF",
        "accent": "#B8251E",
        "accent_hover": "#961C16",
        "text": "#1A1A1A",
        "muted": "#525252",
        "track": "#E5D8D6",
        "border": "#E0C9C6",
    },
    "break": {
        "bg": "#F3FAF6",
        "surface": "#FFFFFF",
        "accent": "#146C43",
        "accent_hover": "#0F5132",
        "text": "#1A1A1A",
        "muted": "#525252",
        "track": "#D3E6DB",
        "border": "#BFD9CA",
    },
    "long_break": {
        "bg": "#F2F7FC",
        "surface": "#FFFFFF",
        "accent": "#155799",
        "accent_hover": "#0F4173",
        "text": "#1A1A1A",
        "muted": "#525252",
        "track": "#D2E0EE",
        "border": "#BED2E6",
    },
}

ERROR_COLOR: str = "#B00020"
ERROR_BG: str = "#FFF0F2"
NOTICE_BG: str = "#FFF4E5"
NOTICE_FG: str = "#663C00"

# ---------------------------------------------------------------------------
# User-visible copy
# ---------------------------------------------------------------------------
APP_TITLE: str = "Pomodoro Clock"

PHASE_LABELS: dict[str, str] = {
    "work": "Work",
    "break": "Break",
    "long_break": "Long Break",
}

PHASE_MARKERS: dict[str, str] = {
    "work": "●",
    "break": "◆",
    "long_break": "★",
}

BTN_START: str = "Start"
BTN_PAUSE: str = "Pause"
BTN_RESUME: str = "Resume"
BTN_STOP: str = "Stop"
BTN_RESET: str = "Reset"
BTN_APPLY: str = "Apply"
BTN_TEST_SOUND: str = "Test sound"
BTN_CONFIRM_RESET: str = "Confirm Reset"
BTN_CANCEL: str = "Cancel"

LABEL_WORK_MIN: str = "Work (min)"
LABEL_BREAK_MIN: str = "Break (min)"
LABEL_LONG_BREAK_MIN: str = "Long break (min)"
HELPER_WORK_RANGE: str = f"Range: {MIN_WORK_MIN}-{MAX_WORK_MIN}"
HELPER_BREAK_RANGE: str = f"Range: {MIN_BREAK_MIN}-{MAX_BREAK_MIN}"
HELPER_LONG_BREAK_RANGE: str = f"Range: {MIN_LONG_BREAK_MIN}-{MAX_LONG_BREAK_MIN}"

LABEL_SETTINGS_TITLE: str = "Settings"
LABEL_AUTO_START: str = "Auto-start next session"
LABEL_MUTE: str = "Mute sound"
LABEL_VOLUME: str = "Volume"
LABEL_DESKTOP_NOTIFY: str = "Desktop notification"
LABEL_BRING_TO_FRONT: str = "Bring window to front when a session ends"
LABEL_CYCLE_PREFIX: str = "Cycle progress (long break every 4th)"

MSG_WORK_COMPLETE: str = "Work session complete. Time for a break!"
MSG_LONG_BREAK_STARTED: str = "Work session complete. Enjoy a long break!"
MSG_BREAK_COMPLETE: str = "Break is over. Time to focus!"
MSG_LONG_BREAK_COMPLETE: str = "Long break complete. Ready for a new cycle!"
MSG_AWAY: str = "A session ended while you were away."
MSG_READY: str = "Ready to focus."

MSG_STORAGE_UNAVAILABLE: str = "Could not save state to disk; continuing in memory."
MSG_STORAGE_CORRUPT: str = (
    "Saved state was corrupted and reset (backup saved as state.json.corrupt)."
)
MSG_AUDIO_FALLBACK: str = "No system audio player found; using system bell."
MSG_AUDIO_FAILED: str = "Audio playback failed; continuing silently."
MSG_NOTIFY_FAILED: str = "Desktop notifications are unavailable on this system."
MSG_ALREADY_RUNNING: str = "Pomodoro is already running."

MSG_SETTINGS_LOCKED: str = "Pause or stop the timer before changing durations."
MSG_SETTINGS_APPLIED: str = "Settings updated."
MSG_SETTINGS_PAUSED_DEFERRED: str = "Settings saved; new durations apply to the next session."
MSG_RESET_CONFIRM: str = "Reset the active session and clear completed counters?"

ERR_REQUIRED: str = "Enter a number."
ERR_TOO_LONG: str = "Value is too long."
ERR_WHOLE_NUMBER: str = "Enter a whole number."

MSG_TK_MISSING: str = (
    "Tkinter is not available in this Python installation.\n"
    "On Debian/Ubuntu, install it with: sudo apt-get install python3-tk\n"
    "On macOS, install the official Python build from https://www.python.org/downloads/."
)
MSG_NO_DISPLAY: str = (
    "No graphical display is available to open Pomodoro Clock.\n"
    "Run this command inside a desktop session (or set DISPLAY / WAYLAND_DISPLAY)."
)

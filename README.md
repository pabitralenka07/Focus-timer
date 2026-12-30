# 🍅 Focus Timer (Pomodoro Clock)

![Zero Dependencies](https://img.shields.io/badge/dependencies-zero-success?style=flat-square)
![Web App](https://img.shields.io/badge/web-HTML%20%7C%20CSS%20%7C%20Vanilla%20JS-38bdf8?style=flat-square)
![Python](https://img.shields.io/badge/python-3.11%2B%20%7C%20Tkinter-3776ab?style=flat-square)
![Tests](https://img.shields.io/badge/tests-node%20%7C%20pytest-22c55e?style=flat-square)

A clean, reliable, zero-runtime-dependency **Pomodoro Clock** available in two editions inside one repository:

- 🌐 **Web App** (`pomodoro-web/`) — Vanilla HTML, CSS, and JavaScript with Web Audio chimes, desktop notifications, SVG progress ring, and multi-tab sync.
- 🖥️ **Desktop App** (`pomodoro/`) — Python 3.11+ & Tkinter with strict type-checked core logic, system audio/notifications, single-instance locking, and persistent disk state.

---

## ✨ Features

### Core Timer Engine (Both Editions)
- ⏱️ **Drift-free timestamp math** — stores `endTime` instead of decrementing counters, staying accurate across throttled tabs, CPU spikes, and sleep.
- 🔄 **4-session Pomodoro cycle** — automatically transitions `Work → Break → Work → … → Long Break` every 4th break.
- 🧊 **Immutable state machine** — pure transition logic (`start`, `pause`, `toggle`, `stop`, `reset`, `tick`, `applySettings`) decoupled from UI and clocks.
- 🛡️ **Sleep & clock-jump safe** — clamps backward clock jumps and advances at most one phase after extended inactivity.
- ⚙️ **Customizable durations & auto-start** — validated integer bounds with optional auto-start anchored to the previous `endTime` to prevent jitter.
- 💾 **Resilient persistence** — schema-versioned state serialization with validation and automatic fallback on corrupt/tampered data.

### 🌐 Web App (`pomodoro-web/`)
- 🌙 **Phase-aware dark theme** with smooth CSS transitions for Work, Break, and Long Break.
- ⭕ **SVG progress ring** & 4-dot cycle tracker with `tabular-nums` digits.
- 🔊 **Web Audio API chimes** (rising tones for work completion, descending for breaks) with mute toggle, volume slider, and test button.
- 🔔 **Browser Notifications** triggered when a session ends in a background tab.
- 🗂️ **Multi-tab synchronization** via the `storage` event.
- ♿ **Accessible by design** — semantic landmarks, `aria-live` status announcements, `:focus-visible` outlines, 44px minimum touch targets, and `prefers-reduced-motion` support.
- ⌨️ **Keyboard shortcuts** — `Space` toggles Start/Pause; `Escape` dismisses the reset confirmation banner.

### 🖥️ Desktop App (`pomodoro/`)
- 🪟 **Native Tkinter UI** with WCAG AA contrast-verified phase themes.
- 🔊 **Cross-platform audio synthesis** (`paplay`, `pw-play`, `aplay` on Linux, native fallback, and Tk bell fallback) with cooldown protection.
- 📣 **System notifications** & optional bring-to-front on session end.
- 🔒 **Single-instance file lock** (`state.lock`) and atomic JSON persistence (`state.json`), with automatic `.corrupt` backup on unreadable state.
- 🧪 **Developer CLI flags** — `--speed <multiplier>` for accelerated testing and `--no-persist` for ephemeral in-memory runs.

---

## 📁 Project Structure

```text
Focus-timer/
├── pomodoro-web/               # Zero-build browser app
│   ├── index.html              # Accessible semantic markup
│   ├── styles.css              # Dark phase-aware theme & responsive layout
│   ├── timer.js                # Pure immutable timer state machine
│   ├── app.js                  # DOM controller, audio, notifications, storage
│   └── tests/
│       └── timer.test.js       # Node.js built-in test runner suite (12 tests)
├── pomodoro/                   # Python 3.11+ desktop app
│   ├── pyproject.toml          # Packaging, pytest, ruff, and mypy config
│   ├── requirements-dev.txt    # Dev tooling (pytest, pytest-cov, ruff, mypy)
│   ├── src/pomodoro/
│   │   ├── __main__.py         # CLI entry point (`pomodoro` / `python -m pomodoro`)
│   │   ├── config.py           # Constants, limits, themes & copy
│   │   ├── core.py             # Pure timer state machine
│   │   ├── controller.py       # Orchestrates clock, audio, notify, storage & UI
│   │   ├── storage.py          # JSON persistence & single-instance lock
│   │   ├── audio.py            # WAV synthesis & system audio playback
│   │   ├── notify.py           # Desktop notifications
│   │   └── ui.py               # Tkinter window & scheduler
│   └── tests/                  # Unit, controller, storage, audio & UI smoke tests
└── .gitignore
```

---

## 🚀 Getting Started

### 🌐 Run the Web App

No build step or package install required. Open directly in a browser or serve locally:

```bash
# Option 1: serve locally with Python
cd pomodoro-web
python3 -m http.server 8000
# Visit http://localhost:8000
```

```bash
# Option 2: open the file directly (macOS)
open pomodoro-web/index.html
```

### 🖥️ Run the Desktop App

Requires **Python 3.11+** with **Tkinter** available.

```bash
cd pomodoro
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
pomodoro
```

> **Linux note:** If Tkinter is missing, install it with `sudo apt-get install python3-tk`.

#### Useful CLI Options

```bash
# Run 60x faster (1 minute per second) for testing
pomodoro --speed 60

# Run without reading or writing state.json
pomodoro --no-persist
```

---

## ⚙️ Configuration Limits

| Setting | Default | Allowed Range | Notes |
| --- | :---: | :---: | --- |
| Work duration | `25` min | `1` – `120` min | Whole numbers only |
| Short break | `5` min | `1` – `60` min | Whole numbers only |
| Long break | `10` min | `1` – `120` min | Every 4th break |
| Auto-start | `false` | `true` / `false` | Anchored to previous `endTime` |
| Audio volume | `0.35` | `0.0` – `1.0` | Configurable with mute toggle |

---

## 🧪 Testing & Code Quality

### Web App Tests (Node.js)

Uses Node's built-in `node:test` runner — no `npm install` needed:

```bash
node --test pomodoro-web/tests/timer.test.js
```

### Desktop App Tests, Linting & Type Checking

```bash
cd pomodoro
pip install -r requirements-dev.txt

pytest --cov          # Run tests with branch coverage
ruff check src tests  # Lint with Ruff
mypy src              # Strict type check on core, controller & storage
```

---

## ⌨️ Keyboard Shortcuts (Web App)

| Key | Action |
| --- | --- |
| `Space` | Toggle Start / Pause / Resume (when focus is outside inputs & buttons) |
| `Escape` | Dismiss the reset confirmation prompt |

---

## 🤝 Contributing

Contributions, issues, and feature requests are welcome!

1. Fork the repository
2. Create a feature branch (`git checkout -b feat/your-feature`)
3. Run the relevant tests (`node --test` and/or `pytest`)
4. Commit your changes (`git commit -m "feat: add your feature"`)
5. Push to your branch and open a Pull Request

---

## 📄 License

No license file is currently specified. Add a `LICENSE` file (e.g. MIT) if you plan to accept open-source redistribution.

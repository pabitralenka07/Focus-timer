"""Pure WAV chime synthesis and non-blocking platform audio playback."""

from __future__ import annotations

import contextlib
import io
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from pomodoro.config import (
    AUDIO_SAMPLE_RATE,
    BREAK_CHIME_FREQS,
    CHIME_COOLDOWN_MS,
    CHIME_RAMP_S,
    CHIME_TONE_S,
    DEFAULT_VOLUME,
    LINUX_AUDIO_PLAYERS,
    MAX_PEAK_AMPLITUDE,
    MSG_AUDIO_FAILED,
    MSG_AUDIO_FALLBACK,
    PCM_16_MAX,
    WORK_CHIME_FREQS,
)


class ChimeKind(StrEnum):
    """Distinct chime patterns for work completion vs break completion."""

    WORK_END = "work_end"
    BREAK_END = "break_end"


@dataclass(frozen=True)
class PlayerSpec:
    """Resolved audio backend for the current platform."""

    backend: str
    command: tuple[str, ...] | None


def _tone_envelope(index: int, total_samples: int, ramp_samples: int) -> float:
    """Return an attack/release envelope in ``[0.0, 1.0]`` with zero endpoints."""
    effective_ramp = min(ramp_samples, total_samples // 2)
    if effective_ramp <= 0:
        return 1.0
    if index < effective_ramp:
        return index / effective_ramp
    if index >= total_samples - effective_ramp:
        return (total_samples - 1 - index) / effective_ramp
    return 1.0


def synthesize_chime(kind: ChimeKind, volume: float = DEFAULT_VOLUME) -> bytes:
    """Purely synthesize a mono 16-bit PCM WAV two-tone chime in memory.

    Args:
        kind: Selects ascending frequencies for work-ended or descending for break-ended.
        volume: Amplitude multiplier clamped to ``[0.0, 1.0]``.
    """
    clamped_volume = max(0.0, min(1.0, float(volume)))
    freqs = WORK_CHIME_FREQS if kind == ChimeKind.WORK_END else BREAK_CHIME_FREQS

    tone_samples = int(round(AUDIO_SAMPLE_RATE * CHIME_TONE_S))
    ramp_samples = int(round(AUDIO_SAMPLE_RATE * CHIME_RAMP_S))
    peak_scale = PCM_16_MAX * MAX_PEAK_AMPLITUDE * clamped_volume

    samples: list[int] = []
    for freq in freqs:
        angular_step = 2.0 * math.pi * freq / AUDIO_SAMPLE_RATE
        for idx in range(tone_samples):
            env = _tone_envelope(idx, tone_samples, ramp_samples)
            raw_sample = int(round(math.sin(angular_step * idx) * env * peak_scale))
            samples.append(max(-PCM_16_MAX, min(PCM_16_MAX, raw_sample)))

    pcm_bytes = struct.pack(f"<{len(samples)}h", *samples)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(AUDIO_SAMPLE_RATE)
        wav_file.writeframes(pcm_bytes)
    return buffer.getvalue()


def select_player(
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> PlayerSpec | None:
    """Select the non-blocking system audio backend for ``platform``."""
    plat = platform if platform is not None else sys.platform
    if plat == "win32":
        return PlayerSpec(backend="winsound", command=None)

    if plat == "darwin":
        afplay_path = which("afplay")
        if afplay_path:
            return PlayerSpec(backend="afplay", command=(afplay_path,))
        return None

    for candidate in LINUX_AUDIO_PLAYERS:
        found = which(candidate)
        if found:
            return PlayerSpec(backend=candidate, command=(found,))
    return None


class SystemPlayer:
    """Non-blocking system audio player using stdlib or OS audio CLI tools.

    Why no threads or ``time.sleep``:
    All playback uses async OS primitives (``winsound.SND_ASYNC`` or
    ``subprocess.Popen``), and temp WAV files are reaped lazily on later
    plays and deterministically on ``cleanup()``.
    """

    def __init__(
        self,
        *,
        clock_ms: Callable[[], int],
        bell_fallback: Callable[[], None] | None = None,
        on_notice: Callable[[str], None] | None = None,
        platform: str | None = None,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self._clock_ms = clock_ms
        self._bell_fallback = bell_fallback
        self._on_notice = on_notice
        self._platform = platform if platform is not None else sys.platform
        self._spec = select_player(self._platform, which=which)

        self._muted: bool = False
        self._volume: float = DEFAULT_VOLUME
        self._last_played_ms: int | None = None
        self._reported_notice: bool = False
        self._active_procs: list[tuple[subprocess.Popen[bytes], Path]] = []

    @property
    def backend_name(self) -> str | None:
        """Return the active audio backend name, or ``None`` if using bell fallback."""
        return self._spec.backend if self._spec is not None else None

    def set_muted(self, muted: bool) -> None:
        """Enable or disable audio output."""
        self._muted = bool(muted)

    def set_volume(self, volume: float) -> None:
        """Set playback volume in ``[0.0, 1.0]``."""
        self._volume = max(0.0, min(1.0, float(volume)))

    def unlock(self) -> None:
        """No-op audio unlock hook for port compatibility."""

    def play(self, kind: ChimeKind) -> None:
        """Play ``kind`` asynchronously if unmuted and outside the cooldown window."""
        self._reap_finished()
        if self._muted or self._volume <= 0.0:
            return

        now_ms = self._clock_ms()
        if self._last_played_ms is not None and (now_ms - self._last_played_ms) < CHIME_COOLDOWN_MS:
            return
        self._last_played_ms = now_ms

        wav_bytes = synthesize_chime(kind, self._volume)

        if self._spec is None:
            self._trigger_bell(MSG_AUDIO_FALLBACK)
            return

        if self._spec.backend == "winsound":
            self._play_winsound(wav_bytes)
            return

        if self._spec.command is not None:
            self._play_subprocess(self._spec.command, wav_bytes)

    def _play_winsound(self, wav_bytes: bytes) -> None:
        try:
            import winsound

            winsound.PlaySound(  # type: ignore[attr-defined]
                wav_bytes,
                winsound.SND_MEMORY | winsound.SND_ASYNC,  # type: ignore[attr-defined]
            )
        except (ImportError, RuntimeError, OSError):
            self._trigger_bell(MSG_AUDIO_FAILED)

    def _play_subprocess(self, command: tuple[str, ...], wav_bytes: bytes) -> None:
        tmp_path: Path | None = None
        try:
            fd, raw_path = tempfile.mkstemp(prefix="pomodoro_chime_", suffix=".wav")
            tmp_path = Path(raw_path)
            with os.fdopen(fd, "wb") as handle:
                handle.write(wav_bytes)
            proc = subprocess.Popen(
                [*command, str(tmp_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._active_procs.append((proc, tmp_path))
        except (OSError, subprocess.SubprocessError):
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink(missing_ok=True)
            self._trigger_bell(MSG_AUDIO_FAILED)

    def _trigger_bell(self, notice: str) -> None:
        if self._bell_fallback is not None:
            with contextlib.suppress(Exception):
                self._bell_fallback()
        if not self._reported_notice:
            self._reported_notice = True
            if self._on_notice is not None:
                self._on_notice(notice)

    def _reap_finished(self) -> None:
        still_running: list[tuple[subprocess.Popen[bytes], Path]] = []
        for proc, path in self._active_procs:
            if proc.poll() is None:
                still_running.append((proc, path))
            else:
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
        self._active_procs = still_running

    def cleanup(self) -> None:
        """Terminate any active audio subprocesses and remove temporary WAV files."""
        for proc, path in self._active_procs:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.5)
                except (OSError, subprocess.SubprocessError):
                    with contextlib.suppress(OSError):
                        proc.kill()
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
        self._active_procs.clear()

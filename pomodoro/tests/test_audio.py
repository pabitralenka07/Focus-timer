"""Unit tests for pure WAV chime synthesis and platform audio player selection."""

from __future__ import annotations

import io
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any

import pytest

from pomodoro.audio import (
    ChimeKind,
    SystemPlayer,
    _tone_envelope,
    select_player,
    synthesize_chime,
)
from pomodoro.config import (
    AUDIO_SAMPLE_RATE,
    CHIME_COOLDOWN_MS,
    CHIME_DURATION_S,
    MAX_PEAK_AMPLITUDE,
    MSG_AUDIO_FAILED,
    MSG_AUDIO_FALLBACK,
    PCM_16_MAX,
)


def _decode_wav(wav_bytes: bytes) -> tuple[int, int, int, int, list[int]]:
    with wave.open(io.BytesIO(wav_bytes), "rb") as reader:
        nframes = reader.getnframes()
        frames = reader.readframes(nframes)
        samples = list(struct.unpack(f"<{nframes}h", frames))
        return (
            reader.getnchannels(),
            reader.getsampwidth(),
            reader.getframerate(),
            nframes,
            samples,
        )


def test_wav_header_duration_and_amplitude() -> None:
    wav_bytes = synthesize_chime(ChimeKind.WORK_END, volume=0.5)
    channels, sampwidth, framerate, nframes, samples = _decode_wav(wav_bytes)
    assert channels == 1
    assert sampwidth == 2
    assert framerate == AUDIO_SAMPLE_RATE
    expected_frames = int(round(AUDIO_SAMPLE_RATE * CHIME_DURATION_S))
    assert nframes == expected_frames

    assert _tone_envelope(0, 1, 10) == 1.0

    peak = max(abs(s) for s in samples)
    max_allowed = int(PCM_16_MAX * MAX_PEAK_AMPLITUDE * 0.5) + 1
    assert 0 < peak <= max_allowed
    assert peak < PCM_16_MAX

    # Attack and release ramps prevent audible clicks at boundaries
    assert abs(samples[0]) == 0
    assert abs(samples[-1]) == 0
    mid = len(samples) // 2
    assert abs(samples[mid - 1]) == 0
    assert abs(samples[mid]) == 0


def test_volume_scaling_silence_and_distinct_chime_kinds() -> None:
    quiet = synthesize_chime(ChimeKind.WORK_END, volume=0.2)
    loud = synthesize_chime(ChimeKind.WORK_END, volume=0.8)
    silent = synthesize_chime(ChimeKind.WORK_END, volume=0.0)
    brk = synthesize_chime(ChimeKind.BREAK_END, volume=0.5)
    wrk = synthesize_chime(ChimeKind.WORK_END, volume=0.5)

    _, _, _, _, quiet_samples = _decode_wav(quiet)
    _, _, _, _, loud_samples = _decode_wav(loud)
    _, _, _, _, silent_samples = _decode_wav(silent)

    assert max(abs(s) for s in loud_samples) > max(abs(s) for s in quiet_samples)
    assert all(s == 0 for s in silent_samples)
    assert wrk != brk


def test_player_selection_by_platform_and_which() -> None:
    assert select_player("win32", which=lambda _: None) is not None
    assert select_player("win32", which=lambda _: None).backend == "winsound"  # type: ignore[union-attr]

    mac_ok = select_player(
        "darwin",
        which=lambda cmd: "/usr/bin/afplay" if cmd == "afplay" else None,
    )
    assert mac_ok is not None and mac_ok.backend == "afplay"
    assert select_player("darwin", which=lambda _: None) is None

    linux_pw = select_player(
        "linux",
        which=lambda cmd: "/usr/bin/pw-play" if cmd == "pw-play" else None,
    )
    assert linux_pw is not None and linux_pw.backend == "pw-play"

    linux_pa = select_player(
        "linux",
        which=lambda cmd: f"/usr/bin/{cmd}" if cmd in {"paplay", "aplay"} else None,
    )
    assert linux_pa is not None and linux_pa.backend == "paplay"
    assert select_player("linux", which=lambda _: None) is None


def test_system_player_cooldown_mute_fallback_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 10_000
    notices: list[str] = []
    bells = 0

    def bell() -> None:
        nonlocal bells
        bells += 1

    # No backend -> bell fallback + single notice
    fallback_player = SystemPlayer(
        clock_ms=lambda: now,
        bell_fallback=bell,
        on_notice=notices.append,
        platform="linux",
        which=lambda _: None,
    )
    assert fallback_player.backend_name is None
    fallback_player.play(ChimeKind.WORK_END)
    assert bells == 1
    assert notices == [MSG_AUDIO_FALLBACK]

    # Within cooldown -> suppressed
    now += CHIME_COOLDOWN_MS - 1
    fallback_player.play(ChimeKind.WORK_END)
    assert bells == 1

    # After cooldown -> bell rings again, notice emitted only once
    now += 2
    fallback_player.play(ChimeKind.WORK_END)
    assert bells == 2
    assert len(notices) == 1

    # Mute and volume=0 suppress playback
    fallback_player.set_muted(True)
    now += CHIME_COOLDOWN_MS + 10
    fallback_player.play(ChimeKind.WORK_END)
    assert bells == 2

    # Subprocess backend spawns Popen and cleans up temp file
    spawned: list[list[str]] = []

    class FakeProc:
        def __init__(self) -> None:
            self.terminated = False
            self.poll_result: int | None = None

        def poll(self) -> int | None:
            return self.poll_result

        def terminate(self) -> None:
            self.terminated = True

        def wait(self, timeout: float | None = None) -> int:
            return 0

    fake_proc = FakeProc()

    def fake_popen(cmd: list[str], **kwargs: Any) -> FakeProc:
        spawned.append(cmd)
        return fake_proc

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    player = SystemPlayer(
        clock_ms=lambda: now,
        bell_fallback=bell,
        on_notice=notices.append,
        platform="darwin",
        which=lambda cmd: "/usr/bin/afplay" if cmd == "afplay" else None,
    )
    player.play(ChimeKind.WORK_END)
    assert len(spawned) == 1
    assert spawned[0][0] == "/usr/bin/afplay"
    wav_path = Path(spawned[0][1])
    assert wav_path.exists()

    player.cleanup()
    assert fake_proc.terminated
    assert not wav_path.exists()

    # Subprocess spawn error falls back cleanly and reports once
    def broken_popen(*args: Any, **kwargs: Any) -> Any:
        raise OSError("cannot exec")

    monkeypatch.setattr(subprocess, "Popen", broken_popen)
    now += CHIME_COOLDOWN_MS + 10
    notices.clear()
    player.play(ChimeKind.BREAK_END)
    assert notices == [MSG_AUDIO_FAILED]

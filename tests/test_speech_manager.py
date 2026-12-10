"""SpeechManager unit tests (no model weights, no audio hardware).

Run: pytest tests/test_speech_manager.py
Covers: volume math, chunking, voice resolution, safe stop/pause, empty-text,
and platform-aware audio backend selection / Linux ducking parsers.
"""

import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import speech_manager as sm  # type: ignore[import-not-found]  # noqa: E402
from speech_manager import SpeechManager  # type: ignore[import-not-found]  # noqa: E402


def _manager(tmp_path, **cfg):
    p = tmp_path / "cfg.json"

    base = {
        "default_voice": "af_heart.pt",
        "default_speed": 1.0,
        "default_volume": 0.85,
        "voices": {"af_heart": "voices/af_heart.pt"},
        "chunking": {"max_chars": 500, "hard_stop": False},
        "audio_backend": "auto",
        "ducking": {"enabled": False},
    }
    base.update(cfg)
    p.write_text(json.dumps(base), encoding="utf-8")
    return SpeechManager(config_path=p)


def test_apply_volume_int16_domain(tmp_path):
    m = _manager(tmp_path)
    wav = np.array([1000, 2000, -3000, 32767, -32768], dtype=np.int16)
    out = np.asarray(m._apply_volume(wav, 0.85))
    # Linear gain in int16 domain: 1000*0.85=850, not collapsed to 1.
    assert out.tolist()[0] == 850
    assert out.tolist()[1] == 1700
    assert out.tolist()[2] == -2550
    assert out.max() <= 32767 and out.min() >= -32768


def test_apply_volume_clips_not_wraps(tmp_path):
    m = _manager(tmp_path)
    wav = np.array([30000], dtype=np.int16)
    out = np.asarray(m._apply_volume(wav, 2.0))
    assert out.tolist() == [32767]


def test_chunk_short_text(tmp_path):
    m = _manager(tmp_path)
    assert m._chunk_text("  hello  ") == ["hello"]
    assert m._chunk_text("   ") == []


def test_chunk_hard_stop_splits(tmp_path):
    m = _manager(tmp_path, chunking={"max_chars": 100, "hard_stop": True})
    chunks = m._chunk_text("x" * 250)
    assert len(chunks) == 3
    assert all(len(c) <= 100 for c in chunks)
    assert "".join(chunks) == "x" * 250


def test_chunk_long_sentence_hard_cut(tmp_path):
    m = _manager(tmp_path, chunking={"max_chars": 100, "hard_stop": False})
    chunks = m._chunk_text("y" * 250)
    assert len(chunks) >= 3
    assert all(len(c) <= 100 for c in chunks)


def test_resolve_voice(tmp_path):
    m = _manager(tmp_path)
    assert m._resolve_voice(None) == "af_heart.pt"
    assert m._resolve_voice("af_heart") == "af_heart.pt"
    assert m._resolve_voice("af_heart.pt") == "af_heart.pt"
    assert m._resolve_voice("custom") == "custom.pt"


def test_stop_before_start_is_safe(tmp_path):
    m = _manager(tmp_path)
    m.stop()  # must not raise
    assert m.is_playing() is False
    assert m.status()["stopped"] is True
    m.pause()
    m.resume()


def test_speak_empty_raises(tmp_path):
    m = _manager(tmp_path)
    # speak() ensures workers start; stub engine to avoid model load.
    m._started = True
    m.engine = object()
    from speech_manager import AudioBackend

    m.backend = AudioBackend("pygame")
    try:
        m.speak("   ")
    except ValueError as exc:
        assert "Empty" in str(exc)
    else:  # noqa: PT012
        raise AssertionError("expected ValueError")


# ---------------------------------------------------------------------------
# Omarchy / Linux support: backend detection + ducking parsers
# ---------------------------------------------------------------------------
def test_backend_candidates_windows():
    assert sm.backend_candidates("win32", which=lambda _n: None) == [
        "winsound",
        "pygame",
    ]


def test_backend_candidates_linux_prefers_pw_play():
    def which(name):
        return "/usr/bin/pw-play" if name == "pw-play" else None

    order = sm.backend_candidates("linux", which=which)
    assert order[0] == "pw-play"
    assert "sounddevice" in order
    assert "pygame" in order
    assert "winsound" not in order


def test_pick_backend_falls_back_from_winsound_on_linux(monkeypatch):
    monkeypatch.setattr(
        sm, "backend_available",
        lambda name, platform=None, which=None: name != "winsound",
    )

    def which(name):
        return "/usr/bin/pw-play" if name == "pw-play" else None

    assert sm.pick_backend("winsound", platform="linux", which=which) == "pw-play"


def test_pick_backend_honors_configured_when_available(monkeypatch):
    monkeypatch.setattr(
        sm, "backend_available", lambda name, platform=None, which=None: True
    )
    assert sm.pick_backend("pygame", platform="linux") == "pygame"


def test_winsound_rejected_off_windows(monkeypatch):
    monkeypatch.setattr(sm.sys, "platform", "linux")
    try:
        sm.AudioBackend("winsound")
    except ValueError as exc:
        assert "Windows" in str(exc)
    else:  # noqa: PT012
        raise AssertionError("expected ValueError")


def test_parse_wpctl_volume():
    assert sm._parse_wpctl_volume("Volume: 0.85") == 0.85
    assert sm._parse_wpctl_volume("Volume: 0.30 [MUTED]") == 0.30
    assert sm._parse_wpctl_volume("garbage") is None


def test_parse_pactl_volume():
    assert sm._parse_pactl_volume(
        "Volume: front-left: 65536 / 85% / -4.23 dB, front-right: 65536 / 85%"
    ) == 85
    assert sm._parse_pactl_volume("garbage") is None


def test_voices_info_lists_voicepacks(tmp_path):
    m = _manager(tmp_path)
    info = m.voices_info()
    assert info["default"] == "af_heart.pt"
    assert "af_heart.pt" in info["voices"]
    assert info["voices"] == sorted(info["voices"])

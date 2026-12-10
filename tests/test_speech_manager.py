"""SpeechManager unit tests (no model weights, no audio hardware).

Run: pytest tests/test_speech_manager.py
Covers: volume math, chunking, voice resolution, safe stop/pause, empty-text.
"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from speech_manager import SpeechManager  # type: ignore[import-not-found]  # noqa: E402


def _manager(tmp_path, **cfg):
    p = tmp_path / "cfg.json"
    import json

    base = {
        "default_voice": "af_heart.pt",
        "default_speed": 1.0,
        "default_volume": 0.85,
        "voices": {"af_heart": "voices/af_heart.pt"},
        "chunking": {"max_chars": 500, "hard_stop": False},
        "audio_backend": "winsound",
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

    m.backend = AudioBackend("winsound")
    try:
        m.speak("   ")
    except ValueError as exc:
        assert "Empty" in str(exc)
    else:  # noqa: PT012
        raise AssertionError("expected ValueError")

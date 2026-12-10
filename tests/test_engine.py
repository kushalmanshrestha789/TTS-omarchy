"""Engine tests that don't require the Kokoro model weights.

Run: pytest tests/test_engine.py
Covers: VoicePack shape validation, blend math, error paths, list_voicepacks.
"""

import sys
import torch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from engine import (  # type: ignore[import-not-found]
    KokoroEngine,
    KokoroEngineError,
    VoicePack,
    blend_voicepacks,
    list_voicepacks,
    validate_voicepack,
)


def _make_pack(path: Path, first_norm: float, second_norm: float) -> Path:
    """Write a valid (510,1,256) voicepack whose half-norms match args.

    A tensor filled with value v over N elements has L2 norm v*sqrt(N), so we
    scale the fill value to hit the requested norms exactly.
    """
    t = torch.zeros(510, 1, 256)
    first_count = 510 * 128
    second_count = 510 * 128
    t[:, :, :128] = first_norm / first_count**0.5
    t[:, :, 128:] = second_norm / second_count**0.5
    torch.save(t, str(path))
    return path


def test_voicepack_shape_validation(tmp_path):
    p = _make_pack(tmp_path / "good.pt", 2.0, 3.0)
    vp = VoicePack(p)
    assert vp.name == "good"
    first, second = vp.norms()
    assert abs(first - 2.0) < 1e-3
    assert abs(second - 3.0) < 1e-3


def test_voicepack_bad_shape_raises(tmp_path):
    bad = tmp_path / "bad.pt"
    torch.save(torch.zeros(100, 1, 256), str(bad))
    try:
        VoicePack(bad)
    except KokoroEngineError as exc:
        assert "Invalid voicepack shape" in str(exc)
    else:  # noqa: PT012
        raise AssertionError("expected KokoroEngineError")


def test_validate_voicepack_missing(tmp_path):
    try:
        validate_voicepack(tmp_path / "does_not_exist.pt")
    except KokoroEngineError as exc:
        assert "not found" in str(exc)
    else:  # noqa: PT012
        raise AssertionError("expected KokoroEngineError")


def test_blend_second_half_only(tmp_path):
    a = _make_pack(tmp_path / "a.pt", 1.0, 5.0)
    b = _make_pack(tmp_path / "b.pt", 1.0, 9.0)
    blended = blend_voicepacks(
        VoicePack(a), VoicePack(b), 0.5, second_half_only=True,
        out_path=tmp_path / "blend.pt",
    )
    # first half unchanged (A's 5.0... wait 1.0), second half blended
    first, second = blended.norms()
    assert abs(first - 1.0) < 1e-4  # unchanged
    assert abs(second - 7.0) < 1e-2  # (0.5*5 + 0.5*9)


def test_blend_weight_range(tmp_path):
    a = _make_pack(tmp_path / "a.pt", 1.0, 5.0)
    b = _make_pack(tmp_path / "b.pt", 1.0, 9.0)
    try:
        blend_voicepacks(VoicePack(a), VoicePack(b), 1.5, second_half_only=True,
                         out_path=tmp_path / "nope.pt")
    except KokoroEngineError as exc:
        assert "Weight" in str(exc)
    else:  # noqa: PT012
        raise AssertionError("expected KokoroEngineError")


def test_list_voicepacks(tmp_path, monkeypatch):
    # Patch the module-level VOICES_DIR to point at tmp_path.
    import engine  # type: ignore[import-not-found]

    monkeypatch.setattr(engine, "VOICES_DIR", tmp_path)
    _make_pack(tmp_path / "af_heart.pt", 1.0, 1.0)
    _make_pack(tmp_path / "Laila.pt", 1.0, 1.0)
    names = list_voicepacks()
    assert "af_heart.pt" in names
    assert "Laila.pt" in names


def test_engine_check_assets(tmp_path, monkeypatch):
    import engine  # type: ignore[import-not-found]

    monkeypatch.setattr(engine, "CONFIG_PATH", tmp_path / "model" / "config.json")
    monkeypatch.setattr(engine, "MODEL_PATH", tmp_path / "model" / "kokoro_english_s2.pth")
    monkeypatch.setattr(engine, "FORK_DIR", tmp_path / "kikiri-tts")
    monkeypatch.setattr(engine, "VOICES_DIR", tmp_path / "voices")
    eng = KokoroEngine(device="cpu", offline=True)
    missing = eng.check_assets()
    assert any("config.json" in m for m in missing)
    assert any("kokoro_english_s2.pth" in m for m in missing)


def test_blend_explicit_out_path(tmp_path):
    a = _make_pack(tmp_path / "a.pt", 1.0, 5.0)
    b = _make_pack(tmp_path / "b.pt", 1.0, 9.0)
    out = tmp_path / "sub" / "mix.pt"
    blended = blend_voicepacks(VoicePack(a), VoicePack(b), 0.25,
                               out_path=out)
    assert out.is_file()
    assert blended.path == out


def test_synthesize_rejects_bad_speed(tmp_path, monkeypatch):
    import engine as eng_mod  # type: ignore[import-not-found]

    eng = eng_mod.KokoroEngine(device="cpu", offline=True)
    eng._ensure_loaded = lambda: setattr(eng, "_pipe", object())  # type: ignore[method-assign]
    try:
        eng.synthesize("hi", "af_heart.pt", speed=9.0)
    except eng_mod.KokoroEngineError as exc:
        assert "Speed" in str(exc)
    else:  # noqa: PT012
        raise AssertionError("expected KokoroEngineError")

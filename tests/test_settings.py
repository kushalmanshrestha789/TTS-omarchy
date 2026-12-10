"""Settings load/save + validation tests. Run: pytest tests/test_settings.py"""

import json
import sys
from pathlib import Path

# Import via filesystem path so tests run without an installed package.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
from settings import Settings, DEFAULTS  # type: ignore[import-not-found]  # noqa: E402


def test_defaults_when_file_missing(tmp_path):
    s = Settings.load(tmp_path / "nope.json")
    assert s.device == "auto"
    assert s.offline is True
    assert s.default_speed == 1.0


def test_missing_keys_fallback(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"device": "cuda"}), encoding="utf-8")
    s = Settings.load(p)
    assert s.device == "cuda"
    assert s.default_voice == DEFAULTS["default_voice"]  # other keys default


def test_invalid_values_fallback(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(
        json.dumps(
            {
                "device": "gpu",
                "default_speed": 5.0,
                "default_volume": 2.0,
                "batch_threads": 99,
            }
        ),
        encoding="utf-8",
    )
    s = Settings.load(p)
    assert s.device == "auto"
    assert s.default_speed == 1.0
    assert s.default_volume == 0.85
    assert s.batch_threads == 2


def test_roundtrip(tmp_path):
    p = tmp_path / "settings.json"
    s = Settings(device="cpu", offline=False, default_voice="af_heart.pt", default_speed=1.5)
    s.save(p)
    loaded = Settings.load(p)
    assert loaded.device == "cpu"
    assert loaded.offline is False
    assert loaded.default_voice == "af_heart.pt"
    assert abs(loaded.default_speed - 1.5) < 1e-6


def test_corrupt_file_falls_back(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text("{ this is not valid json ", encoding="utf-8")
    s = Settings.load(p)
    assert s.device == "auto"


def test_theme_and_voice_validation(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"theme": "neon", "default_voice": ""}), encoding="utf-8")
    s = Settings.load(p)
    assert s.theme == "system"
    assert s.default_voice == DEFAULTS["default_voice"]


def test_save_is_atomic(tmp_path):
    p = tmp_path / "settings.json"
    Settings(device="cpu").save(p)
    assert p.is_file()
    assert not p.with_suffix(".json.tmp").exists()

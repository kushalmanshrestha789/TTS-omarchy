"""Settings load/save.

Single JSON file at app/settings.json. Every field is validated on load;
unknown fields are ignored so old files don't crash a new app version.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

logger = logging.getLogger("kokorotts.settings")

SETTINGS_PATH = Path(__file__).resolve().parent / "settings.json"

DEFAULTS = {
    "device": "auto",
    "offline": True,
    "default_voice": "af_heart.pt",
    "default_speed": 1.0,
    "default_volume": 0.85,
    "batch_threads": 2,
    "batch_max_duration": 60.0,
    "history_enabled": True,
    "theme": "system",
}


@dataclass
class Settings:
    device: str = "auto"
    offline: bool = True
    default_voice: str = "af_heart.pt"
    default_speed: float = 1.0
    default_volume: float = 0.85
    batch_threads: int = 2
    batch_max_duration: float = 60.0
    history_enabled: bool = True
    theme: str = "system"

    @staticmethod
    def load(path: Path | None = None) -> Settings:
        """Load settings from JSON, falling back to defaults for missing keys.

        Unknown keys are dropped. Invalid values fall back to defaults rather
        than raising, so a partially-corrupt file never bricks the app.
        """
        p = path or SETTINGS_PATH
        data: dict = {}
        if p.is_file():
            try:
                with p.open("r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                if isinstance(raw, dict):
                    data = raw
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("Could not read settings %s: %s", p, exc)
                data = {}

        merged = {**DEFAULTS, **data}
        return Settings._validate(merged)

    @staticmethod
    def _validate(d: dict) -> Settings:
        """Coerce/validate fields; drop unknown keys."""
        valid = {k: v for k, v in d.items() if k in asdict(Settings())}
        device = valid.get("device", "auto")
        if device not in ("auto", "cpu", "cuda"):
            device = "auto"

        speed = float(valid.get("default_speed", 1.0))
        if not (0.5 <= speed <= 2.0):
            speed = 1.0

        volume = float(valid.get("default_volume", 0.85))
        if not (0.0 <= volume <= 1.0):
            volume = 0.85

        threads = int(valid.get("batch_threads", 2))
        if not (1 <= threads <= 16):
            threads = 2

        max_dur = float(valid.get("batch_max_duration", 60.0))
        if not (1.0 <= max_dur <= 600.0):
            max_dur = 60.0

        theme = str(valid.get("theme", "system"))
        if theme not in ("system", "light", "dark"):
            theme = "system"

        voice = str(valid.get("default_voice", "af_heart.pt") or "").strip()
        if not voice:
            voice = "af_heart.pt"

        return Settings(
            device=device,
            offline=bool(valid.get("offline", True)),
            default_voice=voice,
            default_speed=speed,
            default_volume=volume,
            batch_threads=threads,
            batch_max_duration=max_dur,
            history_enabled=bool(valid.get("history_enabled", True)),
            theme=theme,
        )

    def save(self, path: Path | None = None) -> None:
        """Write settings back to JSON (atomic: tmp + replace)."""
        p = path or SETTINGS_PATH
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(
            json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8"
        )
        tmp.replace(p)

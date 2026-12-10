"""Kokoro TTS engine.

Pure inference layer — no GUI imports here so it can be driven from scripts,
tests, or the worker thread. All paths are resolved relative to this file,
never the working directory.

Everything that could go wrong is raised as a KokoroEngineError with a clear
message instead of a cryptic torch/transformers traceback.
"""

from __future__ import annotations

import os
import sys
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Tuple

import numpy as np

logger = logging.getLogger("kokorotts.engine")

# ---------------------------------------------------------------------------
# Paths — resolved from __file__, never cwd
# ---------------------------------------------------------------------------
APP_DIR = Path(__file__).resolve().parent
FORK_DIR = APP_DIR / "kikiri-tts"
MODEL_DIR = APP_DIR / "model"
CONFIG_PATH = MODEL_DIR / "config.json"
MODEL_PATH = MODEL_DIR / "kokoro_english_s2.pth"
VOICES_DIR = APP_DIR / "voices"
OUTPUT_DIR = APP_DIR / "outputs"

SAMPLE_RATE = 24000

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
class KokoroEngineError(RuntimeError):
    """Raised for any expected failure (missing assets, bad shapes, offline)."""


# ---------------------------------------------------------------------------
# Data holders
# ---------------------------------------------------------------------------
@dataclass
class BlendResult:
    pack: "VoicePack"
    first_half_norm: float
    second_half_norm: float


@dataclass
class GeneratedClip:
    """One produced WAV, held in memory for the History panel."""

    wav_path: Path
    voice: str
    seconds: float
    bytes_: int = field(default_factory=int)


class VoicePack:
    """A loaded Kokoro voice tensor of shape (510, 1, 256)."""

    def __init__(self, path: Path):
        import torch  # local import: heavy, and only needed when a pack is used

        self.path = path
        try:
            self.tensor = torch.load(str(path), map_location="cpu", weights_only=False)  # nosec
        except Exception as exc:  # noqa: BLE001
            raise KokoroEngineError(
                f"Could not load voicepack {path.name}: {exc}"
            ) from exc
        if self.tensor.shape != (510, 1, 256):
            raise KokoroEngineError(
                f"Invalid voicepack shape {tuple(self.tensor.shape)} in {path.name}; "
                "expected (510, 1, 256)."
            )

    @property
    def name(self) -> str:
        return self.path.stem

    def norms(self) -> Tuple[float, float]:
        """Return (first_half_norm, second_half_norm) for the UI display."""
        first = self.tensor[:, :, :128]
        second = self.tensor[:, :, 128:]
        return float(first.norm().item()), float(second.norm().item())


def list_voicepacks() -> list[str]:
    """Return sorted .pt filenames in the voices folder."""
    if not VOICES_DIR.is_dir():
        return []
    return sorted(p.name for p in VOICES_DIR.iterdir() if p.suffix.lower() == ".pt")


def validate_voicepack(path: Path) -> VoicePack:
    """Load and shape-validate a .pt; raise KokoroEngineError if invalid."""
    if not path.is_file():
        raise KokoroEngineError(f"Voicepack not found: {path}")
    return VoicePack(path)


def blend_voicepacks(
    a: VoicePack,
    b: VoicePack,
    weight: float,
    second_half_only: bool = True,
    out_path: Path | None = None,
) -> VoicePack:
    """Blend two voicepacks.

    mix = A.clone(); if second_half_only: mix[..., 128:] = (1-w)*A[...,128:] + w*B[...,128:]
    Shapes must match exactly.

    If ``out_path`` is given, the blend is written there (callers/tests should
    pass a tmp path). Otherwise it is saved into ``VOICES_DIR``.
    Returns a new VoicePack backed by the written .pt.
    """
    import torch

    if a.tensor.shape != b.tensor.shape:
        raise KokoroEngineError(
            f"Shape mismatch for blend: {a.name} {tuple(a.tensor.shape)} vs "
            f"{b.name} {tuple(b.tensor.shape)}."
        )
    if not (0.0 <= weight <= 1.0):
        raise KokoroEngineError(f"Weight {weight} out of range [0, 1].")

    mix = a.tensor.clone()
    if second_half_only:
        mix[:, :, 128:] = (1.0 - weight) * a.tensor[:, :, 128:] + weight * b.tensor[:, :, 128:]
    else:
        mix = (1.0 - weight) * a.tensor + weight * b.tensor

    if out_path is None:
        VOICES_DIR.mkdir(parents=True, exist_ok=True)
        out_path = VOICES_DIR / f"_blend_{a.name}_vs_{b.name}_{weight:g}.pt"
    else:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    torch.save(mix, str(out_path))  # nosec
    return VoicePack(out_path)


# ---------------------------------------------------------------------------
# Model / pipeline
# ---------------------------------------------------------------------------
class KokoroEngine:
    """Loads the Kokoro model once and synthesizes speech."""

    def __init__(
        self,
        device: str | None = None,
        offline: bool = True,
    ):
        self.device = self._resolve_device(device)
        self.offline = offline
        self._model = None
        self._pipe = None
        self.load_errors: list[str] = []

    @classmethod
    def _resolve_device(cls, device: str | None) -> str:
        """Accept 'auto'/None and resolve to cuda when available, else cpu."""
        if not device or device.strip().lower() == "auto":
            return "cuda" if cls._cuda_available() else "cpu"
        return device

    @staticmethod
    def _cuda_available() -> bool:
        try:
            import torch

            return bool(torch.cuda.is_available())
        except Exception:  # noqa: BLE001
            return False

    # -- asset self-check ---------------------------------------------------
    def check_assets(self) -> list[str]:
        """Return a list of missing/invalid asset paths (empty == all good)."""
        import json as _json

        missing: list[str] = []
        if not CONFIG_PATH.is_file():
            missing.append(f"model/config.json (expected {CONFIG_PATH})")
        else:
            try:
                with CONFIG_PATH.open("r", encoding="utf-8") as fh:
                    _json.load(fh)
            except Exception as exc:  # noqa: BLE001
                missing.append(f"model/config.json invalid ({exc})")
        if not MODEL_PATH.is_file():
            missing.append(f"model/kokoro_english_s2.pth (expected {MODEL_PATH})")
        fork_pkg = FORK_DIR / "kokoro" / "__init__.py"
        if not FORK_DIR.is_dir():
            missing.append(f"kokoro fork at {FORK_DIR}")
        elif not fork_pkg.is_file():
            missing.append(f"kokoro package missing ({fork_pkg})")
        if not VOICES_DIR.is_dir():
            missing.append(f"voices folder at {VOICES_DIR}")
        elif not list_voicepacks():
            missing.append(f"no .pt voicepacks in {VOICES_DIR}")
        return missing

    # -- lazy load ----------------------------------------------------------
    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        self._apply_offline_env()

        # Insert the fork onto sys.path BEFORE importing kokoro.
        if str(FORK_DIR) not in sys.path:
            sys.path.insert(0, str(FORK_DIR))

        try:
            from kokoro import KModel, KPipeline  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            raise KokoroEngineError(
                f"Could not import kokoro from {FORK_DIR}. Is the fork cloned there? "
                f"{exc}"
            ) from exc

        if not CONFIG_PATH.is_file():
            raise KokoroEngineError(f"Missing config: {CONFIG_PATH}")
        if not MODEL_PATH.is_file():
            raise KokoroEngineError(f"Missing model weights: {MODEL_PATH}")

        try:
            self._model = KModel(
                repo_id="hexgrad/Kokoro-82M",
                config=str(CONFIG_PATH),
                model=str(MODEL_PATH),
            ).to(self.device).eval()
            self._pipe = KPipeline(
                lang_code="a", repo_id="hexgrad/Kokoro-82M", model=self._model
            )
        except Exception as exc:  # noqa: BLE001
            raise KokoroEngineError(
                f"Failed to load Kokoro model on device '{self.device}': {exc}"
            ) from exc

    def _apply_offline_env(self) -> None:
        if self.offline:
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
            os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

    # -- synthesis ----------------------------------------------------------
    def synthesize(
        self,
        text: str,
        voice: str,
        speed: float = 1.0,
        on_progress: Callable | None = None,
    ) -> np.ndarray:
        """Synthesize `text` to an int16 WAV array (numpy), SAMPLE_RATE Hz.

        `voice` is a filename in `voices` (``.pt`` suffix optional for
        convenience). `on_progress(chunk_index, total)` is called per
        generator chunk; ``total`` is ``None`` because ``pipe()`` is a
        generator of unknown length. Raises KokoroEngineError on failure.
        """
        self._ensure_loaded()
        if not text or not text.strip():
            raise KokoroEngineError("Empty text — nothing to synthesize.")

        try:
            speed_f = float(speed)
        except (TypeError, ValueError) as exc:
            raise KokoroEngineError(f"Invalid speed {speed!r}.") from exc
        if not (0.5 <= speed_f <= 2.0):
            raise KokoroEngineError(f"Speed {speed_f} out of range [0.5, 2.0].")

        voice_name = voice if voice.lower().endswith(".pt") else voice + ".pt"
        voice_path = VOICES_DIR / voice_name
        if not voice_path.is_file():
            available = ", ".join(list_voicepacks()) or "(none)"
            raise KokoroEngineError(
                f"Voice '{voice}' not found in voices. Available: {available}"
            )

        if self._pipe is None:
            raise KokoroEngineError("Model pipeline not loaded.")

        import torch  # type: ignore[import-not-found]

        chunks: list = []
        for i, res in enumerate(self._pipe(text, voice=str(voice_path), speed=speed_f)):
            # pipe yields Result objects (graphemes, phonemes, audio) with
            # backward-compat __getitem__; older forks yield plain tuples.
            if hasattr(res, "audio"):
                audio = res.audio
            elif isinstance(res, (tuple, list)):
                audio = res[2]
            else:
                audio = res
            if audio is None:
                continue  # quiet pipeline or skipped chunk
            audio = audio.to("cpu").detach()
            chunks.append(audio)
            if on_progress:
                on_progress(i + 1, None)

        if not chunks:
            raise KokoroEngineError("Kokoro produced no audio for the given text.")

        wav = torch.cat(chunks, dim=-1).numpy().flatten()
        wav = (wav * 32767.0).astype(np.int16)
        return wav

    def save_wav(
        self, wav: np.ndarray, voice: str, speed: float, label: str
    ) -> GeneratedClip:
        """Write a WAV to `outputs` and return a GeneratedClip record."""
        import re as _re

        import soundfile as sf  # type: ignore[import-not-found]

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        safe = _re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("._") or "clip"
        path = OUTPUT_DIR / f"{safe}.wav"
        sf.write(str(path), wav, SAMPLE_RATE, subtype="PCM_16")
        return GeneratedClip(
            wav_path=path,
            voice=voice,
            seconds=len(wav) / SAMPLE_RATE,
            bytes_=path.stat().st_size,
        )

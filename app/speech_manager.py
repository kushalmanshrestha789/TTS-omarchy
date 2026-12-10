"""SpeechManager — non-blocking speech queue with audio ducking.

Ported from the proven TTS_App mechanism (Piper-based) into Kokorotts.
Swaps the Piper subprocess generation for the in-process Kokoro engine,
keeping the robust pieces: config-driven voices, sentence chunking,
a generation queue on a worker thread, a playback queue on another worker
thread, and system-volume ducking during speech.

Backend selection: pygame (rich control) or winsound (stdlib, Windows-only).
"auto" tries pygame, falls back to winsound.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import tempfile
import threading
import time
import wave
from pathlib import Path

logger = logging.getLogger("kokorotts.speech")

SAMPLE_RATE = 24000
_SHUTDOWN = object()  # sentinel for worker shutdown


def _resolve_config_path(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit
    here = Path(__file__).resolve().parent
    root_candidate = here.parent / "kokorotts_config.json"
    if root_candidate.is_file():
        return root_candidate
    return here / "kokorotts_config.json"


class AudioBackend:
    """Plays a numpy int16 array via pygame mixer or winsound."""

    def __init__(self, name: str):
        if name not in ("pygame", "winsound"):
            raise ValueError(f"Unknown backend {name!r}")
        self.name = name
        self._stream = None
        self._lock = threading.Lock()
        self._tmp_wav: str | None = None

    def play(self, wav: object) -> None:  # numpy array
        if self.name == "winsound":
            self._play_winsound(wav)
        else:
            self._play_pygame(wav)

    def _play_pygame(self, wav: object) -> None:
        import numpy as np  # type: ignore[import-not-found]
        import pygame  # type: ignore[import-not-found]

        samples = np.ascontiguousarray(np.asarray(wav).flatten()).astype("<i2")
        data = samples.tobytes()
        with self._lock:
            if not pygame.mixer.get_init():
                pygame.mixer.pre_init(frequency=SAMPLE_RATE, size=-16, channels=1)
                pygame.mixer.init()
            self._stream = pygame.mixer.Sound(buffer=data)
            self._stream.play()

    def _play_winsound(self, wav: object) -> None:
        import numpy as np  # type: ignore[import-not-found]

        samples = np.ascontiguousarray(np.asarray(wav).flatten()).astype("<i2")
        data = samples.tobytes()
        import io
        import winsound

        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(data)
        try:
            winsound.PlaySound(
                buf.getvalue(), winsound.SND_MEMORY | winsound.SND_ASYNC
            )
        except RuntimeError:
            # No async-memory playback (e.g. headless/RDP audio):
            # fall back to a reused temp file played by filename.
            if self._tmp_wav is None:
                fd, self._tmp_wav = tempfile.mkstemp(
                    prefix="kokorotts_", suffix=".wav"
                )
                os.close(fd)
            with wave.open(self._tmp_wav, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(SAMPLE_RATE)
                w.writeframes(data)
            winsound.PlaySound(
                self._tmp_wav, winsound.SND_FILENAME | winsound.SND_ASYNC
            )

    def is_busy(self) -> bool:
        try:
            if self.name == "pygame" and self._stream is not None:
                return bool(self._stream.get_busy())
            if self.name == "pygame":
                import pygame  # type: ignore[import-not-found]

                return bool(
                    pygame.mixer.get_init() and pygame.mixer.get_busy()
                )
            return False  # winsound SND_ASYNC exposes no busy state
        except Exception:  # noqa: BLE001
            return False

    def stop(self) -> None:
        try:
            with self._lock:
                if self.name == "pygame":
                    try:
                        import pygame  # type: ignore[import-not-found]

                        if pygame.mixer.get_init():
                            pygame.mixer.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    self._stream = None
                elif self.name == "winsound":
                    import winsound

                    winsound.PlaySound(None, winsound.SND_STOP)  # type: ignore[misc]
        except Exception as exc:  # noqa: BLE001
            logger.debug("backend stop failed: %s", exc)


class SpeechManager:
    """Queues speech, generates via Kokoro, plays non-blocking, ducks volume."""

    def __init__(self, config_path: Path | None = None):
        self.config_path = _resolve_config_path(config_path)
        self.config = self._load_config()
        self.engine = None  # lazy KokoroEngine
        self.voices = self._load_voices()
        self.backend: AudioBackend | None = None
        self._gen_queue: queue.Queue = queue.Queue()
        self._play_queue: queue.Queue = queue.Queue()
        self._gen_thread: threading.Thread | None = None
        self._play_thread: threading.Thread | None = None
        self._paused = False
        self._stopped = False
        self._started = False
        self._lock = threading.Lock()

    # -- config / assets --------------------------------------------------
    def _load_config(self) -> dict:
        if self.config_path.is_file():
            try:
                with self.config_path.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
                return data if isinstance(data, dict) else {}
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("config load failed: %s", exc)
        return {}

    def _load_voices(self) -> dict:
        voices: dict[str, list[str]] = {}
        base = Path(__file__).resolve().parent
        for name, rel in (self.config.get("voices") or {}).items():
            paths = rel if isinstance(rel, list) else [rel]
            resolved = []
            for p in paths:
                full = (base / p) if not Path(p).is_absolute() else Path(p)
                resolved.append(str(full))
            voices[str(name)] = resolved
        return voices

    def _resolve_voice(self, voice: str | None) -> str:
        """Map a logical voice name to a filename in voices/."""
        raw = (voice or self.config.get("default_voice", "af_heart.pt") or "").strip()
        if not raw:
            raise ValueError("No voice specified and no default_voice configured.")
        if raw in self.voices and self.voices[raw]:
            return Path(self.voices[raw][0]).name
        return raw if raw.lower().endswith(".pt") else raw + ".pt"

    def _ensure_started(self) -> None:
        with self._lock:
            if self._started:
                return
            try:
                from .engine import KokoroEngine  # type: ignore[import-not-found]
            except ImportError:
                from engine import KokoroEngine  # type: ignore[import-not-found,no-redef]

            device = str(self.config.get("device", "cpu") or "cpu")
            offline = bool(self.config.get("offline", True))
            self.engine = KokoroEngine(device=device, offline=offline)
            self.backend = AudioBackend(self._pick_backend())
            self._gen_thread = threading.Thread(
                target=self._gen_loop, daemon=True, name="kokoro-gen"
            )
            self._play_thread = threading.Thread(
                target=self._play_loop, daemon=True, name="kokoro-play"
            )
            self._gen_thread.start()
            self._play_thread.start()
            self._started = True

    def _pick_backend(self) -> str:
        raw = str(self.config.get("audio_backend", "auto") or "auto").lower()
        if raw in ("pygame", "winsound"):
            return raw
        try:
            import pygame  # noqa: F401  # type: ignore[import-not-found]

            return "pygame"
        except Exception:  # noqa: BLE001
            return "winsound"

    # -- public API -------------------------------------------------------
    def speak(
        self,
        text: str,
        voice: str | None = None,
        speed: float | None = None,
        volume: float | None = None,
    ) -> int:
        """Queue `text` for synthesis + playback (non-blocking).

        Returns the number of chunks queued. Raises ValueError/KokoroEngineError
        on empty text or unresolvable voice so HTTP callers can return 400.
        """
        self._ensure_started()
        assert self.engine is not None
        if not text or not text.strip():
            raise ValueError("Empty text — nothing to queue.")
        voice_name = self._resolve_voice(voice)
        speed_f = (
            speed
            if speed is not None
            else float(self.config.get("default_speed", 1.0))
        )
        volume_f = (
            volume
            if volume is not None
            else float(self.config.get("default_volume", 0.85))
        )
        chunks = self._chunk_text(text)
        if not chunks:
            raise ValueError("Empty text — nothing to queue.")
        with self._lock:
            self._stopped = False
        for chunk in chunks:
            self._gen_queue.put(
                {"text": chunk, "voice": voice_name, "speed": speed_f,
                 "volume": volume_f}
            )
        return len(chunks)

    def stop(self) -> None:
        """Safe to call before start. Drains both queues, stops audio."""
        with self._lock:
            self._stopped = True
            self._paused = False
        self._drain(self._gen_queue)
        self._drain(self._play_queue)
        if self.backend is not None:
            self.backend.stop()

    @staticmethod
    def _drain(q: queue.Queue) -> None:
        try:
            while True:
                q.get_nowait()
                q.task_done()
        except queue.Empty:
            pass

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    def shutdown(self) -> None:
        """Request worker threads to exit (daemon fallback still applies)."""
        try:
            self._gen_queue.put(_SHUTDOWN)
            self._play_queue.put(_SHUTDOWN)
        except Exception:  # noqa: BLE001
            pass

    def status(self) -> dict:
        return {
            "playing": self.is_playing(),
            "paused": self._paused,
            "stopped": self._stopped,
            "gen_pending": self._gen_queue.qsize(),
            "play_pending": self._play_queue.qsize(),
        }

    def is_playing(self) -> bool:
        if self.backend is None:
            return False
        if not self._gen_queue.empty() or not self._play_queue.empty():
            return True
        return self._is_playing()

    # -- helpers ----------------------------------------------------------
    def _is_playing(self) -> bool:
        try:
            if self.backend is None:
                return False
            return self.backend.is_busy()
        except Exception:  # noqa: BLE001
            return False

    def _chunk_text(self, text: str) -> list[str]:
        """Split text into chunks respecting max_chars and hard stops."""
        settings = self.config.get("chunking", {}) or {}
        try:
            max_chars = int(settings.get("max_chars", 500))
        except (TypeError, ValueError):
            max_chars = 500
        max_chars = max(50, min(5000, max_chars))
        hard_stop = bool(settings.get("hard_stop", False))
        skip_codes = bool(settings.get("skip_code_blocks", False))

        if skip_codes:
            text = re.sub(r"`{3,}[\s\S]*?`{3,}", "", text)
        stripped = text.strip()
        if not stripped:
            return []
        if len(stripped) <= max_chars:
            return [stripped]
        if hard_stop:
            # Hard cut at max_chars boundaries (no sentence awareness).
            return [
                stripped[i : i + max_chars].strip()
                for i in range(0, len(stripped), max_chars)
                if stripped[i : i + max_chars].strip()
            ]

        chunks: list[str] = []
        parts = re.split(r"(?<=[.!?])\s+", stripped)
        current = ""
        for part in parts:
            # A single over-long sentence is hard-cut so it can't wedge the queue.
            while len(part) > max_chars:
                if current.strip():
                    chunks.append(current.strip())
                    current = ""
                chunks.append(part[:max_chars].strip())
                part = part[max_chars:].strip()
            candidate = f"{current} {part}".strip() if current else part
            if len(candidate) > max_chars and current:
                if current.strip():
                    chunks.append(current.strip())
                current = part
            else:
                current = candidate
        if current.strip():
            chunks.append(current.strip())
        return chunks

    def _apply_volume(self, wav: object, volume: float) -> object:
        """Apply a clipped linear gain in the int16 domain."""
        import numpy as np  # type: ignore[import-not-found]

        try:
            gain = max(0.0, min(2.0, float(volume)))
            arr = np.asarray(wav, dtype=np.float32) * gain
            return np.clip(arr, -32768.0, 32767.0).astype(np.int16)
        except Exception as exc:  # noqa: BLE001
            logger.debug("volume apply failed: %s", exc)
            return wav

    def _duck(self, seconds: float) -> None:
        """Lower system master volume during speech, then restore it.

        Sleeps in small slices so pause/stop stay responsive.
        """
        total = max(float(seconds), 0.05)
        if not self.config.get("ducking", {}).get("enabled", False):
            self._sleep_interruptible(total)
            return
        try:
            level = float(self.config.get("ducking", {}).get("level", 0.2))
        except (TypeError, ValueError):
            level = 0.2
        level = max(0.0, min(0.9, level))
        try:
            from comtypes import CLSCTX_ALL  # type: ignore[import-not-found]
            from ctypes import POINTER, cast  # noqa: F401

            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore[import-not-found]

            device = AudioUtilities.GetSpeakers()
            interface = device.Activate(
                IAudioEndpointVolume._iid_, CLSCTX_ALL, None
            )
            vol = cast(interface, POINTER(IAudioEndpointVolume))
            original = float(vol.GetMasterVolumeLevelScalar())
            ducked = max(0.0, min(1.0, original * (1.0 - level)))
            vol.SetMasterVolumeLevelScalar(ducked, None)
            try:
                self._sleep_interruptible(total)
            finally:
                try:
                    vol.SetMasterVolumeLevelScalar(original, None)
                except Exception:  # noqa: BLE001
                    logger.debug("duck restore failed")
        except Exception as exc:  # noqa: BLE001
            logger.debug("ducking unavailable: %s", exc)
            self._sleep_interruptible(total)

    def _sleep_interruptible(self, total: float) -> None:
        end = time.monotonic() + total
        while True:
            if self._stopped:
                return
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.05, remaining))

    # -- worker loops -----------------------------------------------------
    def _gen_loop(self) -> None:
        while True:
            item = self._gen_queue.get()
            try:
                if item is _SHUTDOWN or item is None:
                    return
                if self._stopped:
                    continue
                assert self.engine is not None
                wav = self.engine.synthesize(
                    item["text"], item["voice"], item["speed"]
                )
                if not self._stopped:
                    self._play_queue.put(
                        {"wav": wav, "volume": item["volume"],
                         "seconds": len(wav) / float(SAMPLE_RATE)}
                    )
            except Exception as exc:  # noqa: BLE001
                logger.error("gen failed: %s", exc)
            finally:
                self._gen_queue.task_done()

    def _play_loop(self) -> None:
        while True:
            item = self._play_queue.get()
            try:
                if item is _SHUTDOWN or item is None:
                    return
                if self._stopped:
                    continue
                if self._paused:
                    # Re-queue so pause doesn't drop audio.
                    self._play_queue.put(item)
                    time.sleep(0.05)
                    continue
                assert self.backend is not None
                wav = self._apply_volume(item["wav"], item.get("volume", 1.0))
                self.backend.play(wav)
                self._duck(float(item.get("seconds", 0.1)))
            except Exception as exc:  # noqa: BLE001
                logger.error("play failed: %s", exc)
            finally:
                self._play_queue.task_done()

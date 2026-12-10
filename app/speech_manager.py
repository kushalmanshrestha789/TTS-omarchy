"""SpeechManager — non-blocking speech queue with audio ducking.

Ported from the proven TTS_App mechanism (Piper-based) into Kokorotts.
Swaps the Piper subprocess generation for the in-process Kokoro engine,
keeping the robust pieces: config-driven voices, sentence chunking,
a generation queue on a worker thread, a playback queue on another worker
thread, and system-volume ducking during speech.

Backends: ``pw-play`` (PipeWire — the Omarchy/Arch Linux default),
``sounddevice`` (PortAudio), ``pygame``, and Windows-only ``winsound``.
"auto" picks a working backend for the current platform.
Ducking: WirePlumber (wpctl) or PulseAudio (pactl) on Linux, pycaw on Windows.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Callable

# pygame prints a banner on import unless this is set first.
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

logger = logging.getLogger("kokorotts.speech")

SAMPLE_RATE = 24000
_SHUTDOWN = object()  # sentinel for worker shutdown

ALL_BACKENDS = ("pw-play", "sounddevice", "pygame", "winsound")


def _resolve_config_path(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit
    here = Path(__file__).resolve().parent
    root_candidate = here.parent / "kokorotts_config.json"
    if root_candidate.is_file():
        return root_candidate
    return here / "kokorotts_config.json"


def _platform(platform: str | None = None) -> str:
    return platform or sys.platform


def backend_candidates(
    platform: str | None = None,
    which: Callable[[str], str | None] | None = None,
) -> list[str]:
    """Backend preference order for a platform ("auto" mode)."""
    plat = _platform(platform)
    which = which or shutil.which
    if plat.startswith("win"):
        return ["winsound", "pygame"]
    if plat.startswith("linux"):
        order: list[str] = []
        if which("pw-play"):
            order.append("pw-play")
        order.extend(["sounddevice", "pygame"])
        return order
    return ["sounddevice", "pygame"]


def backend_available(
    name: str,
    platform: str | None = None,
    which: Callable[[str], str | None] | None = None,
) -> bool:
    """True if `name` can actually be used on this platform right now."""
    plat = _platform(platform)
    which = which or shutil.which
    if name == "winsound":
        return plat.startswith("win")
    if name == "pw-play":
        return which("pw-play") is not None
    if name == "sounddevice":
        try:
            import sounddevice  # noqa: F401  # type: ignore[import-not-found]

            return True
        except Exception:  # noqa: BLE001
            return False
    if name == "pygame":
        try:
            import pygame  # noqa: F401  # type: ignore[import-not-found]

            return True
        except Exception:  # noqa: BLE001
            return False
    return False


def pick_backend(
    preferred: str | None = None,
    platform: str | None = None,
    which: Callable[[str], str | None] | None = None,
) -> str:
    """Resolve a config value (or "auto") to a usable backend name.

    A configured backend that does not exist on this platform (e.g. winsound
    in a config copied from Windows to Omarchy) falls back to auto-detection
    instead of failing.
    """
    plat = _platform(platform)
    raw = str(preferred or "auto").strip().lower()
    if raw != "auto" and raw in ALL_BACKENDS:
        if backend_available(raw, plat, which):
            return raw
        logger.info("Audio backend %r unavailable on %s; using auto", raw, plat)
    for name in backend_candidates(plat, which):
        if backend_available(name, plat, which):
            return name
    raise ValueError(
        "No usable audio backend found. On Omarchy install PipeWire "
        "(pw-play) or portaudio (sounddevice)."
    )


# -- system volume helpers (Linux) -----------------------------------------
def _parse_wpctl_volume(text: str) -> float | None:
    match = re.search(r"Volume:\s*([0-9]+(?:\.[0-9]+)?)", text)
    return float(match.group(1)) if match else None


def _parse_pactl_volume(text: str) -> int | None:
    match = re.search(r"(\d+)%", text)
    return int(match.group(1)) if match else None


def _run_quiet(cmd: list[str], timeout: float = 3.0) -> str:
    result = subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, check=False
    )
    return result.stdout


def _wpctl_get_volume() -> float | None:
    try:
        return _parse_wpctl_volume(
            _run_quiet(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _wpctl_set_volume(value: float) -> None:
    percent = max(0, min(150, int(round(value * 100))))
    subprocess.run(
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{percent}%"],
        capture_output=True, timeout=3.0, check=True,
    )


def _pactl_get_volume() -> int | None:
    try:
        return _parse_pactl_volume(
            _run_quiet(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _pactl_set_volume(percent: int) -> None:
    subprocess.run(
        ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{percent}%"],
        capture_output=True, timeout=3.0, check=True,
    )


# -- pw-play process registry (shared across instances) ---------------------
_ACTIVE_PROCS: set[subprocess.Popen] = set()
_PROCS_LOCK = threading.Lock()


def _stop_active_procs() -> None:
    with _PROCS_LOCK:
        procs = list(_ACTIVE_PROCS)
        _ACTIVE_PROCS.clear()
    for proc in procs:
        if proc.poll() is None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
    for proc in procs:
        if proc.poll() is None:
            try:
                proc.wait(timeout=1.0)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass


def _write_wav_bytes(path: str, data: bytes) -> None:
    with wave.open(path, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        handle.writeframes(data)


class AudioBackend:
    """Plays a numpy int16 array via pw-play, sounddevice, pygame or winsound."""

    def __init__(self, name: str):
        if name not in ALL_BACKENDS:
            raise ValueError(f"Unknown backend {name!r}")
        if name == "winsound" and not sys.platform.startswith("win"):
            raise ValueError("winsound backend is Windows-only")
        if name == "pw-play" and shutil.which("pw-play") is None:
            raise ValueError("pw-play not found (install PipeWire)")
        self.name = name
        self._stream = None
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._tmp_wav: str | None = None

    def play(self, wav: object) -> None:  # numpy array
        import numpy as np  # type: ignore[import-not-found]

        samples = np.ascontiguousarray(np.asarray(wav).flatten()).astype("<i2")
        if self.name == "sounddevice":
            self._play_sounddevice(samples)
            return
        data = samples.tobytes()
        if self.name == "winsound":
            self._play_winsound(data)
        elif self.name == "pw-play":
            self._play_pwplay(data)
        else:
            self._play_pygame(data)

    def _play_pwplay(self, data: bytes) -> None:
        with self._lock:
            if self._tmp_wav is None:
                fd, self._tmp_wav = tempfile.mkstemp(
                    prefix="kokorotts_", suffix=".wav"
                )
                os.close(fd)
            _write_wav_bytes(self._tmp_wav, data)
            self._stop_proc()
            self._proc = subprocess.Popen(
                ["pw-play", self._tmp_wav],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with _PROCS_LOCK:
                _ACTIVE_PROCS.add(self._proc)

    def _play_sounddevice(self, samples: object) -> None:
        import sounddevice as sd  # type: ignore[import-not-found]

        with self._lock:
            try:
                sd.stop()
            except Exception:  # noqa: BLE001
                pass
            sd.play(samples, SAMPLE_RATE, blocking=False)

    def _play_pygame(self, data: bytes) -> None:
        import pygame  # type: ignore[import-not-found]

        with self._lock:
            if not pygame.mixer.get_init():
                pygame.mixer.pre_init(frequency=SAMPLE_RATE, size=-16, channels=1)
                pygame.mixer.init()
            self._stream = pygame.mixer.Sound(buffer=data)
            self._stream.play()

    def _play_winsound(self, data: bytes) -> None:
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
            _write_wav_bytes(self._tmp_wav, data)
            winsound.PlaySound(
                self._tmp_wav, winsound.SND_FILENAME | winsound.SND_ASYNC
            )

    def is_busy(self) -> bool:
        try:
            if self.name == "pw-play":
                with self._lock:
                    return self._proc is not None and self._proc.poll() is None
            if self.name == "sounddevice":
                import sounddevice as sd  # type: ignore[import-not-found]

                stream = sd.get_stream()
                return bool(stream is not None and stream.active)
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

    def _stop_proc(self) -> None:
        """Terminate this backend's pw-play process (lock already held)."""
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        with _PROCS_LOCK:
            _ACTIVE_PROCS.discard(proc)
        if proc.poll() is None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass

    def stop(self) -> None:
        try:
            with self._lock:
                if self.name == "pw-play":
                    self._stop_proc()
                self._stream = None
            if self.name == "pw-play":
                _stop_active_procs()
            elif self.name == "sounddevice":
                import sounddevice as sd  # type: ignore[import-not-found]

                sd.stop()
            elif self.name == "pygame":
                import pygame  # type: ignore[import-not-found]

                if pygame.mixer.get_init():
                    pygame.mixer.stop()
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

            device = str(self.config.get("device", "auto") or "auto")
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
        return pick_backend(raw)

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

    def available_voices(self) -> list[str]:
        """Existing .pt voicepacks, by filename, from config and voices/."""
        names: set[str] = set()
        for paths in self.voices.values():
            for item in paths:
                path = Path(item)
                if path.suffix.lower() == ".pt" and path.is_file():
                    names.add(path.name)
        voices_dir = Path(__file__).resolve().parent / "voices"
        if voices_dir.is_dir():
            names.update(
                p.name for p in voices_dir.iterdir() if p.suffix.lower() == ".pt"
            )
        return sorted(names)

    def voices_info(self) -> dict:
        """Voice list for the bar widget: filenames plus a usable default."""
        voices = self.available_voices()
        try:
            default = self._resolve_voice(None)
        except ValueError:
            default = ""
        if default not in voices:
            default = voices[0] if voices else ""
        return {"voices": voices, "default": default}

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
        ducking = self.config.get("ducking", {}) or {}
        if not ducking.get("enabled", False):
            self._sleep_interruptible(total)
            return
        try:
            level = float(ducking.get("level", 0.2))
        except (TypeError, ValueError):
            level = 0.2
        level = max(0.0, min(0.9, level))
        try:
            restore = self._lower_system_volume(level)
        except Exception as exc:  # noqa: BLE001
            logger.debug("ducking unavailable: %s", exc)
            self._sleep_interruptible(total)
            return
        try:
            self._sleep_interruptible(total)
        finally:
            try:
                restore()
            except Exception:  # noqa: BLE001
                logger.debug("duck restore failed")

    def _lower_system_volume(self, level: float) -> Callable[[], None]:
        """Duck master volume by `level` (0-0.9); return a restore callback."""
        if sys.platform.startswith("win"):
            return self._lower_windows_volume(level)
        if sys.platform.startswith("linux"):
            return self._lower_linux_volume(level)
        raise RuntimeError("System volume ducking is not supported here")

    @staticmethod
    def _lower_windows_volume(level: float) -> Callable[[], None]:
        from ctypes import POINTER, cast

        from comtypes import CLSCTX_ALL  # type: ignore[import-not-found]
        from pycaw.pycaw import (  # type: ignore[import-not-found]
            AudioUtilities,
            IAudioEndpointVolume,
        )

        device = AudioUtilities.GetSpeakers()
        interface = device.Activate(
            IAudioEndpointVolume._iid_, CLSCTX_ALL, None
        )
        vol = cast(interface, POINTER(IAudioEndpointVolume))
        original = float(vol.GetMasterVolumeLevelScalar())
        ducked = max(0.0, min(1.0, original * (1.0 - level)))
        vol.SetMasterVolumeLevelScalar(ducked, None)

        def restore() -> None:
            vol.SetMasterVolumeLevelScalar(original, None)

        return restore

    @staticmethod
    def _lower_linux_volume(level: float) -> Callable[[], None]:
        original = _wpctl_get_volume()
        if original is not None:
            _wpctl_set_volume(original * (1.0 - level))
            return lambda: _wpctl_set_volume(original)
        original_pct = _pactl_get_volume()
        if original_pct is not None:
            _pactl_set_volume(max(0, int(round(original_pct * (1.0 - level)))))
            return lambda: _pactl_set_volume(original_pct)
        raise RuntimeError("wpctl/pactl not found — is PipeWire running?")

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

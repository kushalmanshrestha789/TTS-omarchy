"""PySide6 GUI for Kokorotts.

Tabs: Speak, Blend, Batch, History. Plus Settings / Add-voicepack / Tips.
All heavy work runs on worker threads so the UI never freezes.

Design tokens live in DESIGN_TOKENS below — local models invent
slightly-off hex/spacing, so values are explicit and shared.
"""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

from PySide6.QtWidgets import (  # type: ignore[unresolved-import]
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import Qt, QThread, Signal  # type: ignore[unresolved-import]

from .engine import (  # type: ignore[import-not-found]
    KokoroEngine,
    KokoroEngineError,
    SAMPLE_RATE,
    blend_voicepacks,
    list_voicepacks,
    validate_voicepack,
)
from .settings import Settings  # type: ignore[import-not-found]

logger = logging.getLogger("kokorotts.gui")

# ---------------------------------------------------------------------------
# Shared design tokens (explicit so the model can't drift)
# ---------------------------------------------------------------------------
DESIGN_TOKENS = {
    # Cross-platform stack: Segoe UI (Windows), Inter (Omarchy), Cantarell, Noto.
    "font_family": "Segoe UI, Inter, Cantarell, Noto Sans, sans-serif",
    "font_size": 10,
    "margins": 12,
    "spacing": 8,
    "accent_hex": "#2E86DE",
    "panel_hex": "#F5F6FA",
    "dark_bg": "#1E1E1E",
    "dark_fg": "#E8E8E8",
}

TIPS_TEXT = (
    "Tips\n"
    "• Punctuation controls pauses and pitch (? ! , ...).\n"
    "• Keep sentences short — long sentences sound flat.\n"
    "• Write numbers and abbreviations out in words "
    "(e.g. 'twenty three', 'doctor').\n"
    "• For long narration use the Batch tab or POST /speak, "
    "not a huge GET URL."
)

SAMPLE_SENTENCE = "Hello! This is a short preview of the blended voice."


def _voices_dir() -> Path:
    """Locate the voices folder relative to this file."""
    return Path(__file__).resolve().parent / "voices"


def _apply_gain(wav, volume: float):
    """Apply linear gain in int16 domain (shared with SpeechManager math)."""
    import numpy as np  # type: ignore[import-not-found]

    gain = max(0.0, min(2.0, float(volume)))
    arr = np.asarray(wav, dtype=np.float32) * gain
    return np.clip(arr, -32768.0, 32767.0).astype(np.int16)


def _play_wav(wav) -> None:
    """Play int16 audio via the best backend for this platform.

    Windows: winsound, then pygame. Linux/Omarchy: pw-play (PipeWire),
    sounddevice, then pygame.
    """
    try:
        try:
            from .speech_manager import (  # type: ignore[import-not-found]
                ALL_BACKENDS,
                AudioBackend,
                backend_candidates,
            )
        except ImportError:
            from speech_manager import (  # type: ignore[import-not-found,no-redef]
                ALL_BACKENDS,
                AudioBackend,
                backend_candidates,
            )

        errors: list[str] = []
        order = backend_candidates()
        for name in order + [n for n in ALL_BACKENDS if n not in order]:
            try:
                AudioBackend(name).play(wav)
                return
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {exc}")
        raise KokoroEngineError("Playback failed: " + "; ".join(errors))
    except KokoroEngineError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise KokoroEngineError(f"Playback failed: {exc}") from exc


def _stop_audio() -> None:
    try:
        try:
            from .speech_manager import (  # type: ignore[import-not-found]
                ALL_BACKENDS,
                AudioBackend,
            )
        except ImportError:
            from speech_manager import (  # type: ignore[import-not-found,no-redef]
                ALL_BACKENDS,
                AudioBackend,
            )

        for name in ALL_BACKENDS:
            try:
                AudioBackend(name).stop()
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# Workers
# ---------------------------------------------------------------------------
class SynthesizeWorker(QThread):
    """Runs engine.synthesize off the UI thread; emits wav + label."""

    finished_signal = Signal(object, str)  # wav array, label
    error_signal = Signal(str)
    progress_signal = Signal(int)

    def __init__(self, engine: KokoroEngine, text: str, voice: str, speed: float):
        super().__init__()
        self._engine = engine
        self._text = text
        self._voice = voice
        self._speed = speed

    def run(self) -> None:  # noqa: D401
        try:
            wav = self._engine.synthesize(
                self._text, self._voice, self._speed,
                on_progress=lambda i, _t: self.progress_signal.emit(int(i)),
            )
            label = f"speech_{int(time.time())}"
            self.finished_signal.emit(wav, label)
        except KokoroEngineError as exc:
            self.error_signal.emit(f"Engine: {exc}")
        except Exception as exc:  # noqa: BLE001
            self.error_signal.emit(f"Unexpected: {exc}")


class BlendWorker(QThread):
    """Runs blend off the UI thread; emits a VoicePack."""

    finished_signal = Signal(object)  # VoicePack
    error_signal = Signal(str)

    def __init__(self, a: str, b: str, weight: float, second_half_only: bool,
                 out_path=None):
        super().__init__()
        self._a = a
        self._b = b
        self._weight = weight
        self._second_half_only = second_half_only
        self._out_path = out_path

    def run(self) -> None:  # noqa: D401
        try:
            pack_a = validate_voicepack(_voices_dir() / self._a)
            pack_b = validate_voicepack(_voices_dir() / self._b)
            blended = blend_voicepacks(
                pack_a, pack_b, self._weight, self._second_half_only,
                out_path=self._out_path,
            )
            self.finished_signal.emit(blended)
        except KokoroEngineError as exc:
            self.error_signal.emit(f"Engine: {exc}")
        except Exception as exc:  # noqa: BLE001
            self.error_signal.emit(f"Unexpected: {exc}")


class BatchWorker(QThread):
    """Batch-synthesize lines off the UI thread with cancel support."""

    progress_signal = Signal(int, int)
    finished_signal = Signal(str)
    error_signal = Signal(str)

    def __init__(self, engine: KokoroEngine, lines: list[str], voice: str,
                 speed: float, gap_ms: int, mode: str, out_path: str):
        super().__init__()
        self._engine = engine
        self._lines = lines
        self._voice = voice
        self._speed = speed
        self._gap_ms = gap_ms
        self._mode = mode
        self._out_path = out_path
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:  # noqa: D401
        try:
            import numpy as np  # type: ignore[import-not-found]
            import soundfile as sf  # type: ignore[import-not-found]

            gap = np.zeros(int(SAMPLE_RATE * self._gap_ms / 1000.0),
                           dtype=np.int16)
            if self._mode == "per-line":
                out_dir = Path(self._out_path)
                out_dir.mkdir(parents=True, exist_ok=True)
                for i, line in enumerate(self._lines):
                    if self._cancel:
                        self.finished_signal.emit(f"Cancelled at {i}/{len(self._lines)}")
                        return
                    wav = self._engine.synthesize(line, self._voice, self._speed)
                    sf.write(str(out_dir / f"line_{i + 1:03d}.wav"), wav,
                             SAMPLE_RATE, subtype="PCM_16")
                    self.progress_signal.emit(i + 1, len(self._lines))
                self.finished_signal.emit(f"Done: {len(self._lines)} files in {out_dir}")
            else:
                parts: list = []
                for i, line in enumerate(self._lines):
                    if self._cancel:
                        self.finished_signal.emit(f"Cancelled at {i}/{len(self._lines)}")
                        return
                    wav = self._engine.synthesize(line, self._voice, self._speed)
                    if parts:
                        parts.append(gap)
                    parts.append(np.asarray(wav).flatten())
                    self.progress_signal.emit(i + 1, len(self._lines))
                combined = np.concatenate(parts) if parts else np.zeros(0, dtype=np.int16)
                out = Path(self._out_path)
                out.parent.mkdir(parents=True, exist_ok=True)
                sf.write(str(out), combined, SAMPLE_RATE, subtype="PCM_16")
                self.finished_signal.emit(f"Done: {len(self._lines)} lines -> {out.name}")
        except KokoroEngineError as exc:
            self.error_signal.emit(f"Engine: {exc}")
        except Exception as exc:  # noqa: BLE001
            self.error_signal.emit(f"Unexpected: {exc}")


# ---------------------------------------------------------------------------
# Dialogs
# ---------------------------------------------------------------------------
class SettingsDialog(QDialog):
    """Edits Settings and persists on accept."""

    def __init__(self, settings: Settings, voice_options: list[str]):
        super().__init__()
        self.setWindowTitle("Kokorotts Settings")
        layout = QFormLayout(self)

        self._device = QComboBox()
        self._device.addItems(["auto", "cpu", "cuda"])
        self._device.setCurrentText(settings.device)
        layout.addRow("Device:", self._device)

        self._offline = QCheckBox("Offline mode (HF_HUB_OFFLINE=1)")
        self._offline.setChecked(settings.offline)
        layout.addRow(self._offline)

        self._voice = QComboBox()
        self._voice.addItems(voice_options or ["(none found)"])
        if settings.default_voice in (voice_options or []):
            self._voice.setCurrentText(settings.default_voice)
        layout.addRow("Default voice:", self._voice)

        self._speed = QSlider(Qt.Orientation.Horizontal)
        self._speed.setRange(50, 200)
        self._speed.setValue(int(settings.default_speed * 100))
        layout.addRow("Default speed (0.5x-2.0x):", self._speed)

        self._volume = QSlider(Qt.Orientation.Horizontal)
        self._volume.setRange(0, 100)
        self._volume.setValue(int(settings.default_volume * 100))
        layout.addRow("Default volume (0-1):", self._volume)

        self._threads = QComboBox()
        self._threads.addItems([str(n) for n in range(1, 17)])
        self._threads.setCurrentText(str(settings.batch_threads))
        layout.addRow("Batch threads:", self._threads)

        self._dur = QLineEdit(str(settings.batch_max_duration))
        layout.addRow("Batch max duration (s):", self._dur)

        self._hist = QCheckBox("Enable history")
        self._hist.setChecked(settings.history_enabled)
        layout.addRow(self._hist)

        self._theme = QComboBox()
        self._theme.addItems(["system", "light", "dark"])
        self._theme.setCurrentText(settings.theme)
        layout.addRow("Theme:", self._theme)

        buttons = QHBoxLayout()
        ok_btn = QPushButton("Save")
        ok_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(ok_btn)
        buttons.addWidget(cancel_btn)
        row = QWidget()
        row.setLayout(buttons)
        layout.addRow(row)

    def collect(self) -> Settings:
        try:
            max_dur = float(self._dur.text())
        except ValueError:
            max_dur = 60.0
        return Settings(
            device=self._device.currentText(),
            offline=self._offline.isChecked(),
            default_voice=self._voice.currentText(),
            default_speed=self._speed.value() / 100.0,
            default_volume=self._volume.value() / 100.0,
            batch_threads=int(self._threads.currentText()),
            batch_max_duration=max_dur,
            history_enabled=self._hist.isChecked(),
            theme=self._theme.currentText(),
        )


# ---------------------------------------------------------------------------
# Tabs
# ---------------------------------------------------------------------------
class SpeakTab(QWidget):
    """Single-text synthesis with voice/speed/volume controls."""

    def __init__(self, engine: KokoroEngine, settings: Settings):
        super().__init__()
        self._engine = engine
        self._settings = settings
        self._worker: SynthesizeWorker | None = None
        self._last_wav = None
        self._last_label = ""
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(
            DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"],
        )
        self._layout.setSpacing(DESIGN_TOKENS["spacing"])

        self._text = QPlainTextEdit()
        self._text.setPlaceholderText("Type or paste text to synthesize…")
        self._layout.addWidget(self._text)

        controls = QHBoxLayout()
        self._voice = QComboBox()
        self._voice.addItems(list_voicepacks() or ["(none found)"])
        if settings.default_voice in list_voicepacks():
            self._voice.setCurrentText(settings.default_voice)
        self._voice.setMinimumWidth(140)
        controls.addWidget(QLabel("Voice:"))
        controls.addWidget(self._voice)

        self._speed = QSlider(Qt.Orientation.Horizontal)
        self._speed.setRange(50, 200)
        self._speed.setValue(int(settings.default_speed * 100))
        self._speed_label = QLabel(f"{settings.default_speed:.2f}x")
        self._speed.valueChanged.connect(
            lambda v: self._speed_label.setText(f"{v / 100:.2f}x")
        )
        controls.addWidget(QLabel("Speed:"))
        controls.addWidget(self._speed)
        controls.addWidget(self._speed_label)

        self._volume = QSlider(Qt.Orientation.Horizontal)
        self._volume.setRange(0, 100)
        self._volume.setValue(int(settings.default_volume * 100))
        self._volume_label = QLabel(f"{settings.default_volume:.2f}")
        self._volume.valueChanged.connect(
            lambda v: self._volume_label.setText(f"{v / 100:.2f}")
        )
        controls.addWidget(QLabel("Volume:"))
        controls.addWidget(self._volume)
        controls.addWidget(self._volume_label)
        controls.addStretch(1)
        self._layout.addLayout(controls)

        self._status = QLabel("Ready")
        self._layout.addWidget(self._status)

        btns = QHBoxLayout()
        self._synth_btn = QPushButton("Synthesize")
        self._synth_btn.clicked.connect(self._start)
        self._play_btn = QPushButton("Play")
        self._play_btn.clicked.connect(self._play)
        self._play_btn.setEnabled(False)
        self._stop_btn = QPushButton("Stop")
        self._stop_btn.clicked.connect(lambda: _stop_audio())
        self._save_btn = QPushButton("Save WAV as…")
        self._save_btn.clicked.connect(self._save)
        self._save_btn.setEnabled(False)
        for b in (self._synth_btn, self._play_btn, self._stop_btn, self._save_btn):
            btns.addWidget(b)
        self._layout.addLayout(btns)

    def refresh_voices(self) -> None:
        current = self._voice.currentText()
        self._voice.clear()
        self._voice.addItems(list_voicepacks() or ["(none found)"])
        if current in [self._voice.itemText(i) for i in range(self._voice.count())]:
            self._voice.setCurrentText(current)

    def _start(self) -> None:
        text = self._text.toPlainText().strip()
        if not text:
            self._status.setText("Enter text first.")
            return
        speed = self._speed.value() / 100.0
        self._status.setText("Synthesizing…")
        self._synth_btn.setEnabled(False)
        self._worker = SynthesizeWorker(self._engine, text, self._voice.currentText(), speed)
        self._worker.finished_signal.connect(self._on_done)
        self._worker.error_signal.connect(self._on_error)
        self._worker.progress_signal.connect(lambda i: self._status.setText(f"Synthesizing… chunk {i}"))
        self._worker.finished.connect(lambda: self._synth_btn.setEnabled(True))
        self._worker.start()

    def _on_done(self, wav, label: str) -> None:
        self._last_wav = wav
        self._last_label = label
        self._status.setText(f"Done: {label} ({len(wav)} samples)")
        self._play_btn.setEnabled(True)
        self._save_btn.setEnabled(True)
        if self._settings.history_enabled:
            try:
                self._engine.save_wav(wav, self._voice.currentText(), self._speed.value() / 100.0, label)
            except Exception as exc:  # noqa: BLE001
                logger.debug("history save failed: %s", exc)

    def _on_error(self, msg: str) -> None:
        self._status.setText(f"Error: {msg}")
        self._synth_btn.setEnabled(True)

    def _play(self) -> None:
        if self._last_wav is None:
            return
        try:
            _stop_audio()
            _play_wav(_apply_gain(self._last_wav, self._volume.value() / 100.0))
            self._status.setText(f"Playing: {self._last_label}")
        except KokoroEngineError as exc:
            self._status.setText(f"Error: {exc}")

    def _save(self) -> None:
        if self._last_wav is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save WAV", f"{self._last_label}.wav", "WAV (*.wav)")
        if not path:
            return
        try:
            import soundfile as sf  # type: ignore[unresolved-import]

            sf.write(path, _apply_gain(self._last_wav, self._volume.value() / 100.0),
                     SAMPLE_RATE, subtype="PCM_16")
            self._status.setText(f"Saved: {path}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"Save failed: {exc}")


class BlendTab(QWidget):
    """Blend two voicepacks into a new .pt."""

    def __init__(self, engine: KokoroEngine):
        super().__init__()
        self._engine = engine
        self._worker: BlendWorker | None = None
        self._last_pack = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(
            DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"],
        )

        form = QFormLayout()
        self._a = QComboBox()
        self._a.addItems(list_voicepacks() or ["(none found)"])
        self._a.currentTextChanged.connect(self._update_norms)
        self._b = QComboBox()
        self._b.addItems(list_voicepacks() or ["(none found)"])
        self._b.currentTextChanged.connect(self._update_norms)
        self._weight = QSlider(Qt.Orientation.Horizontal)
        self._weight.setRange(0, 100)
        self._weight.setValue(50)
        self._weight_label = QLabel("0.50")
        self._weight.valueChanged.connect(
            lambda v: self._weight_label.setText(f"{v / 100:.2f}")
        )
        self._half_only = QCheckBox("Second-half only (keep A's first half)")
        self._half_only.setChecked(True)
        form.addRow("Voice A:", self._a)
        form.addRow("Voice B:", self._b)
        form.addRow("Weight:", self._weight)
        form.addRow(self._half_only)
        self._layout.addLayout(form)

        self._norms = QLabel("Select two voices to see norms.")
        self._layout.addWidget(self._norms)
        self._status = QLabel("Ready")
        self._layout.addWidget(self._status)

        btns = QHBoxLayout()
        blend_btn = QPushButton("Blend")
        blend_btn.clicked.connect(self._start)
        self._preview_btn = QPushButton("Preview")
        self._preview_btn.clicked.connect(self._preview)
        self._preview_btn.setEnabled(False)
        self._save_btn = QPushButton("Save as…")
        self._save_btn.clicked.connect(self._save_as)
        self._save_btn.setEnabled(False)
        for b in (blend_btn, self._preview_btn, self._save_btn):
            btns.addWidget(b)
        self._layout.addLayout(btns)
        self._update_norms()

    def refresh_voices(self) -> None:
        for box in (self._a, self._b):
            cur = box.currentText()
            box.clear()
            box.addItems(list_voicepacks() or ["(none found)"])
            if cur in [box.itemText(i) for i in range(box.count())]:
                box.setCurrentText(cur)
        self._update_norms()

    def _update_norms(self) -> None:
        try:
            a = validate_voicepack(_voices_dir() / self._a.currentText())
            b = validate_voicepack(_voices_dir() / self._b.currentText())
            fa, sa = a.norms()
            fb, sb = b.norms()
            self._norms.setText(
                f"A {a.name}: first={fa:.2f} second={sa:.2f} | "
                f"B {b.name}: first={fb:.2f} second={sb:.2f}"
            )
        except Exception:  # noqa: BLE001
            self._norms.setText("Select two valid voicepacks to see norms.")

    def _start(self) -> None:
        if self._a.currentText() == self._b.currentText():
            self._status.setText("Choose two different voices.")
            return
        self._status.setText("Blending…")
        self._worker = BlendWorker(
            self._a.currentText(),
            self._b.currentText(),
            self._weight.value() / 100.0,
            self._half_only.isChecked(),
        )
        self._worker.finished_signal.connect(self._on_done)
        self._worker.error_signal.connect(self._on_error)
        self._worker.start()

    def _on_done(self, pack) -> None:
        self._last_pack = pack
        fa, sa = pack.norms()
        self._status.setText(f"Blended → {pack.name} (first={fa:.2f} second={sa:.2f})")
        self._preview_btn.setEnabled(True)
        self._save_btn.setEnabled(True)
        self.refresh_voices()

    def _on_error(self, msg: str) -> None:
        self._status.setText(f"Error: {msg}")

    def _preview(self) -> None:
        if self._last_pack is None:
            return
        self._status.setText("Previewing…")
        try:
            wav = self._engine.synthesize(SAMPLE_SENTENCE, self._last_pack.path.name, 1.0)
            _stop_audio()
            _play_wav(wav)
            self._status.setText(f"Previewing {self._last_pack.name}…")
        except KokoroEngineError as exc:
            self._status.setText(f"Error: {exc}")

    def _save_as(self) -> None:
        if self._last_pack is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save blended voice", str(_voices_dir() / f"{self._last_pack.name}.pt"),
            "Voicepack (*.pt)",
        )
        if not path:
            return
        try:
            dest = Path(path)
            if dest.parent != _voices_dir():
                # Copy into voices/ so it appears in the dropdown.
                target = _voices_dir() / dest.name
                shutil.copyfile(self._last_pack.path, target)
                validate_voicepack(target)
            else:
                shutil.copyfile(self._last_pack.path, dest)
            self._status.setText(f"Saved → {Path(path).name}")
            self.refresh_voices()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"Save failed: {exc}")


class BatchTab(QWidget):
    """Batch-synthesize a text file line-by-line (worker thread + cancel)."""

    def __init__(self, engine: KokoroEngine, settings: Settings):
        super().__init__()
        self._engine = engine
        self._settings = settings
        self._worker: BatchWorker | None = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(
            DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"],
        )

        row1 = QHBoxLayout()
        self._file = QLineEdit()
        self._file.setPlaceholderText("path to .txt (one utterance per line)")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._pick_file)
        row1.addWidget(self._file)
        row1.addWidget(browse)
        self._layout.addLayout(row1)

        row2 = QHBoxLayout()
        self._voice = QComboBox()
        self._voice.addItems(list_voicepacks() or ["(none found)"])
        self._speed = QSlider(Qt.Orientation.Horizontal)
        self._speed.setRange(50, 200)
        self._speed.setValue(int(settings.default_speed * 100))
        row2.addWidget(QLabel("Voice:"))
        row2.addWidget(self._voice)
        row2.addWidget(QLabel("Speed:"))
        row2.addWidget(self._speed)
        self._layout.addLayout(row2)

        row3 = QHBoxLayout()
        self._gap = QLineEdit("250")
        self._gap.setMaximumWidth(80)
        self._mode = QComboBox()
        self._mode.addItems(["combined", "per-line"])
        row3.addWidget(QLabel("Silence gap (ms):"))
        row3.addWidget(self._gap)
        row3.addWidget(QLabel("Output mode:"))
        row3.addWidget(self._mode)
        row3.addStretch(1)
        self._layout.addLayout(row3)

        row4 = QHBoxLayout()
        self._out = QLineEdit()
        self._out.setPlaceholderText("output .wav (combined) or folder (per-line)")
        out_btn = QPushButton("Choose…")
        out_btn.clicked.connect(self._pick_out)
        row4.addWidget(self._out)
        row4.addWidget(out_btn)
        self._layout.addLayout(row4)

        self._progress = QLabel("0 / 0")
        self._layout.addWidget(self._progress)

        btns = QHBoxLayout()
        self._run_btn = QPushButton("Run Batch")
        self._run_btn.clicked.connect(self._start)
        self._cancel_btn = QPushButton("Cancel")
        self._cancel_btn.clicked.connect(self._cancel)
        self._cancel_btn.setEnabled(False)
        btns.addWidget(self._run_btn)
        btns.addWidget(self._cancel_btn)
        self._layout.addLayout(btns)

    def refresh_voices(self) -> None:
        cur = self._voice.currentText()
        self._voice.clear()
        self._voice.addItems(list_voicepacks() or ["(none found)"])
        if cur in [self._voice.itemText(i) for i in range(self._voice.count())]:
            self._voice.setCurrentText(cur)

    def _pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select text file", "", "Text (*.txt)")
        if path:
            self._file.setText(path)

    def _pick_out(self) -> None:
        if self._mode.currentText() == "per-line":
            d = QFileDialog.getExistingDirectory(self, "Output folder")
            if d:
                self._out.setText(d)
        else:
            p, _ = QFileDialog.getSaveFileName(self, "Output WAV", "", "WAV (*.wav)")
            if p:
                self._out.setText(p)

    def _start(self) -> None:
        path = self._file.text().strip()
        if not path or not Path(path).is_file():
            self._progress.setText("Select a file first.")
            return
        try:
            with open(path, encoding="utf-8") as fh:
                lines = [ln.strip() for ln in fh if ln.strip()]
        except OSError as exc:
            self._progress.setText(f"Could not read file: {exc}")
            return
        if not lines:
            self._progress.setText("File has no non-empty lines.")
            return
        try:
            gap_ms = max(0, min(5000, int(self._gap.text().strip() or "0")))
        except ValueError:
            gap_ms = 250
        out = self._out.text().strip() or str(
            Path(__file__).resolve().parent / "outputs" / f"batch_{int(time.time())}.wav"
            if self._mode.currentText() == "combined"
            else Path(__file__).resolve().parent / "outputs" / f"batch_{int(time.time())}"
        )
        self._run_btn.setEnabled(False)
        self._cancel_btn.setEnabled(True)
        self._worker = BatchWorker(
            self._engine, lines, self._voice.currentText(),
            self._speed.value() / 100.0, gap_ms,
            self._mode.currentText(), out,
        )
        self._worker.progress_signal.connect(lambda a, b: self._progress.setText(f"{a} / {b}"))
        self._worker.finished_signal.connect(self._on_done)
        self._worker.error_signal.connect(self._on_error)
        self._worker.finished.connect(lambda: (self._run_btn.setEnabled(True), self._cancel_btn.setEnabled(False)))
        self._worker.start()

    def _cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self._progress.setText("Cancelling…")

    def _on_done(self, msg: str) -> None:
        self._progress.setText(msg)

    def _on_error(self, msg: str) -> None:
        self._progress.setText(f"Error: {msg}")


class HistoryTab(QWidget):
    """Shows generated clips from `outputs` with play + save."""

    def __init__(self, engine: KokoroEngine):
        super().__init__()
        self._engine = engine
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(
            DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"],
        )

        self._table = QTableWidget()
        self._table.setColumnCount(6)
        self._table.setHorizontalHeaderLabels(["File", "Voice", "Seconds", "Bytes", "Play", "Save"])
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)  # pi-lens-ignore: reportAttributeAccessIssue
        self._layout.addWidget(self._table)

        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self._reload)
        self._layout.addWidget(refresh)
        self._reload()

    def _reload(self) -> None:
        import soundfile as sf  # type: ignore[unresolved-import]

        self._table.setRowCount(0)
        out = Path(__file__).resolve().parent / "outputs"
        if not out.is_dir():
            return
        rows = sorted(
            [p for p in out.iterdir() if p.suffix.lower() == ".wav"],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        self._table.setRowCount(len(rows))
        for i, p in enumerate(rows):
            try:
                info = sf.info(str(p))
                seconds = info.duration
            except Exception:  # noqa: BLE001
                seconds = 0.0
            self._table.setItem(i, 0, QTableWidgetItem(p.name))
            self._table.setItem(i, 1, QTableWidgetItem("(unknown)"))
            self._table.setItem(i, 2, QTableWidgetItem(f"{seconds:.2f}"))
            self._table.setItem(i, 3, QTableWidgetItem(str(p.stat().st_size)))
            play_btn = QPushButton("Play")
            play_btn.clicked.connect(lambda _=False, fp=p: self._play_file(fp))
            self._table.setCellWidget(i, 4, play_btn)
            save_btn = QPushButton("Save…")
            save_btn.clicked.connect(lambda _=False, fp=p: self._save_file(fp))
            self._table.setCellWidget(i, 5, save_btn)

    def _play_file(self, path: Path) -> None:
        try:
            import soundfile as sf  # type: ignore[unresolved-import]

            data, _sr = sf.read(str(path), dtype="int16")
            _stop_audio()
            _play_wav(data)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Play failed", str(exc))

    def _save_file(self, path: Path) -> None:
        dest, _ = QFileDialog.getSaveFileName(self, "Save WAV", path.name, "WAV (*.wav)")
        if dest:
            try:
                shutil.copyfile(path, dest)
            except OSError as exc:
                QMessageBox.warning(self, "Save failed", str(exc))


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------
class MainWindow(QWidget):
    """Top-level window wiring tabs + settings/add-voicepack/tips actions."""

    def __init__(self, engine: KokoroEngine, settings: Settings):
        super().__init__()
        self.setWindowTitle("Kokorotts — Offline Kokoro TTS")
        self.resize(760, 580)

        self._engine = engine
        self._settings = settings

        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            DESIGN_TOKENS["margins"], DESIGN_TOKENS["margins"],
            DESIGN_TOKENS["margins"], DESIGN_TOKENS["margins"],
        )
        self._tabs = QTabWidget()
        self._speak = SpeakTab(engine, settings)
        self._blend = BlendTab(engine)
        self._batch = BatchTab(engine, settings)
        self._history = HistoryTab(engine)
        self._tabs.addTab(self._speak, "Speak")
        self._tabs.addTab(self._blend, "Blend")
        self._tabs.addTab(self._batch, "Batch")
        self._tabs.addTab(self._history, "History")
        layout.addWidget(self._tabs)

        bar = QHBoxLayout()
        settings_btn = QPushButton("Settings…")
        settings_btn.clicked.connect(self.open_settings)
        add_btn = QPushButton("Add voicepack…")
        add_btn.clicked.connect(self.add_voicepack)
        tips_btn = QPushButton("Tips")
        tips_btn.clicked.connect(self.show_tips)
        refresh_btn = QPushButton("Refresh voices")
        refresh_btn.clicked.connect(self.refresh_voices)
        for b in (settings_btn, add_btn, tips_btn, refresh_btn):
            bar.addWidget(b)
        bar.addStretch(1)
        layout.addLayout(bar)

        self._apply_theme()

    def refresh_voices(self) -> None:
        self._speak.refresh_voices()
        self._blend.refresh_voices()
        self._batch.refresh_voices()

    def _apply_theme(self) -> None:
        theme = self._settings.theme
        if theme == "dark":
            self.setStyleSheet(
                f"QWidget {{ background-color: {DESIGN_TOKENS['dark_bg']}; "
                f"color: {DESIGN_TOKENS['dark_fg']}; }}"
            )
        elif theme == "light":
            self.setStyleSheet(
                f"QWidget {{ background-color: {DESIGN_TOKENS['panel_hex']}; color: #111111; }}"
            )
        else:
            self.setStyleSheet("")

    def open_settings(self) -> None:
        dlg = SettingsDialog(self._settings, list_voicepacks())
        if dlg.exec() == QDialog.Accepted:  # pi-lens-ignore: reportAttributeAccessIssue
            self._settings = dlg.collect()
            self._settings.save()
            self._apply_theme()

    def add_voicepack(self) -> None:
        src, _ = QFileDialog.getOpenFileName(self, "Choose .pt voicepack", "", "Voicepack (*.pt)")
        if not src:
            return
        try:
            pack = validate_voicepack(Path(src))
        except KokoroEngineError as exc:
            QMessageBox.warning(self, "Invalid voicepack", str(exc))
            return
        dest = _voices_dir() / Path(src).name
        try:
            _voices_dir().mkdir(parents=True, exist_ok=True)
            if Path(src).resolve() != dest.resolve():
                shutil.copyfile(src, dest)
            validate_voicepack(dest)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Copy failed", str(exc))
            return
        fa, sa = pack.norms()
        QMessageBox.information(
            self, "Voicepack added",
            f"{dest.name} (first={fa:.2f} second={sa:.2f}) now in the dropdown.",
        )
        self.refresh_voices()

    def show_tips(self) -> None:
        QMessageBox.information(self, "Kokorotts tips", TIPS_TEXT)

# Kokorotts — Offline Kokoro-82M TTS Desktop App

A polished, **fully offline** text-to-speech desktop app built around an
already-working **Kokoro-82M** English fine-tune (a custom voice). No cloud
APIs, no network calls during use.

## What it is
- A PySide6 GUI with four tabs: **Speak**, **Blend**, **Batch**, **History**.
- Pure-inference engine (`engine.py`) with no GUI imports, so it's also
  script-usable.
- A settings system (`settings.py`) persisted to `app/settings.json`.
- Offline by default (`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`).

## Layout
```
kokorotts/
├── app/
│   ├── engine.py      # Kokoro inference, no GUI imports
│   ├── gui.py         # PySide6 GUI (4 tabs + settings dialog)
│   ├── main.py        # entry point (sys.path + offline env + launch)
│   ├── settings.py    # settings load/save
│   ├── requirements.txt
│   ├── run.bat        # launcher
│   └── outputs/       # generated WAVs
├── model/             # DROP: config.json + kokoro_english_s2.pth
├── kikiri-tts/        # CLONE the hexgrad/kokoro fork here (kokoro/ submodule)
├── voices/            # DROP your custom .pt voicepacks (shape 510x1x256)
├── tests/             # pytest tests
├── MEMORY.md          # agent memory / progress checkpoints
└── build.md           # spec
```

## Setup (assets are your responsibility — the model can't download them offline)
1. Clone the Kokoro fork into `kikiri-tts/`:
   ```
   git clone https://github.com/hexgrad/kokoro kikiri-tts
   ```
   The `kokoro/` package must be importable from `kikiri-tts/kokoro`.
2. Drop your fine-tune weights at `model/kokoro_english_s2.pth` and its
   `config.json` (same directory).
3. Drop custom voicepacks into `voices/` — each must be a PyTorch tensor of
   shape **(510, 1, 256)**.

## Run
```
app\run.bat
```
or
```
python -m app.main
```

## CPU vs CUDA
This machine's torch is **CPU-only**. The CUDA path (RTX 3060) is gated on
`torch.cuda.is_available()` and requires a CUDA torch wheel — see
`requirements.txt`. Select device in Settings (`auto`/`cpu`/`cuda`).

## Design tokens
Hex/spacing values are explicit in `gui.py::DESIGN_TOKENS` so a local model
can't drift slightly off.

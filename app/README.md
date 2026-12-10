# Kokorotts — Offline Kokoro-82M TTS Desktop App

A polished, **fully offline** text-to-speech desktop app built around an
already-working **Kokoro-82M** English fine-tune (a custom voice). No cloud
APIs, no network calls during use.

Runs on **Windows 10/11** and on **Omarchy / Arch Linux** (Hyprland + PipeWire).

## What it is
- A PySide6 GUI with four tabs: **Speak**, **Blend**, **Batch**, **History**.
- Pure-inference engine (`engine.py`) with no GUI imports, so it's also
  script-usable.
- A settings system (`settings.py`) persisted to `app/settings.json`.
- Offline by default (`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`).
- An HTTP control server (`server.py`) plus a small CLI (`cli.py`) so
  hotkeys/pipelines can drive speech on Omarchy.

## Layout
```
kokorotts/
├── manifest.json      # Omarchy plugin manifest (bar widget)
├── BarWidget.qml      # Quickshell bar widget + popup card
├── i18n/              # widget translations
├── app/
│   ├── engine.py      # Kokoro inference, no GUI imports
│   ├── gui.py         # PySide6 GUI (4 tabs + settings dialog)
│   ├── main.py        # entry point (sys.path + offline env + launch)
│   ├── settings.py    # settings load/save
│   ├── server.py      # HTTP control server (127.0.0.1:8082)
│   ├── speech_manager.py  # queue + playback backends + ducking
│   ├── cli.py         # `kokorotts-say` client (speak/stop/status)
│   ├── requirements.txt
│   ├── model/         # DROP: config.json + kokoro_english_s2.pth
│   ├── kikiri-tts/    # CLONE the hexgrad/kokoro fork here (kokoro/ submodule)
│   ├── voices/        # DROP your custom .pt voicepacks (shape 510x1x256)
│   └── outputs/       # generated WAVs
├── tests/             # pytest tests
├── start-gui.sh       # Linux/Omarchy GUI launcher
├── run_server.sh      # Linux/Omarchy server launcher
├── install-omarchy.sh # Omarchy/Arch installer (deps, venv, wrappers, .desktop, bar widget)
├── MEMORY.md          # agent memory / progress checkpoints
└── build.md           # spec
```

## Setup (assets are your responsibility — the model can't download them offline)
1. Clone the Kokoro fork into `app/kikiri-tts/`:
   ```
   git clone https://github.com/hexgrad/kokoro app/kikiri-tts
   ```
   The `kokoro/` package must be importable from `app/kikiri-tts/kokoro`.
2. Drop your fine-tune weights at `app/model/kokoro_english_s2.pth` and its
   `config.json` (same directory).
3. Drop custom voicepacks into `app/voices/` — each must be a PyTorch tensor
   of shape **(510, 1, 256)**. They appear in the GUI dropdown and the bar
   widget's voice chips.

## Run (Windows)
```
app\run.bat
```
or
```
python -m app.main
```

## Run (Omarchy / Arch Linux)
Quick install (system deps, venv, launchers, desktop entry):
```
bash install-omarchy.sh
```

Then:
```
kokorotts                      # GUI (also in the Omarchy menu)
kokorotts-server               # HTTP control server
kokorotts-say speak "hello"    # queue speech (starts the server if needed)
kokorotts-say speak --selection  # read highlighted text
kokorotts-say speak --selection --voice af_heart.pt
kokorotts-say speak --selection --toggle  # stop if playing, else read
kokorotts-say stop|pause|resume|status|health
```

Manual run without the installer:
```
start-gui.sh
run_server.sh
```

Suggested `~/.config/hypr/bindings.lua` entries (`SUPER + ALT + S` toggles:
stop when speaking, otherwise read the selection immediately):
```lua
o.bind("SUPER + SHIFT + K", "Kokorotts TTS", "uwsm-app -- kokorotts")
o.bind("SUPER + ALT + S", "Kokorotts: read selection / stop", "kokorotts-say speak --selection --toggle")
o.bind("SUPER + ALT + PRINT", "Kokorotts: read screen area", "omarchy-capture-text && kokorotts-say speak --clipboard")
```

Omarchy notes:
- Audio uses PipeWire (`pw-play`); `sounddevice` via PortAudio and `pygame`
  are fallbacks. Set `"audio_backend": "auto"` in `kokorotts_config.json`.
- Ducking lowers the system volume with WirePlumber (`wpctl`) and falls back
  to `pactl`; it is skipped cleanly when neither is available.
- Native deps: `portaudio`, `espeak-ng`, `libsndfile`, `wl-clipboard`
  (the installer adds them with pacman).
- The installer pins Python 3.12 via `uv` so torch/PySide6 wheels resolve
  reliably; override with `KOKOROTTS_PYTHON=3.13`. CPU torch is installed by
  default, CUDA when `nvidia-smi` works (override with `KOKOROTTS_TORCH=cpu|cuda`).
- GUI and server auto-select `auto` device; `.desktop` app id is `kokorotts`.

### Omarchy bar widget
The plugin manifest lives at the repository root so it installs with the
standard Omarchy command:
```
omarchy plugin add https://github.com/kushalmanshrestha789/TTS-omarchy.git --enable
```
`bash install-omarchy.sh` copies `manifest.json`, `BarWidget.qml` and
`i18n/en.json` from the repo root to
`~/.config/omarchy/plugins/kokorotts.speech` and, when `omarchy-shell` is
running, enables it in the bar's right section:
```
omarchy plugin validate ~/.config/omarchy/plugins/kokorotts.speech
omarchy plugin enable kokorotts.speech --section right
```
- Left click opens the card. Pick a voice from the chips (fetched from
  `/voices`, saved with `omarchy bar set kokorotts.speech voice <file>`), then
  Read selection, Read clipboard, Read screen area (OCR), Pause/Resume, Stop.
  Right click stops speech.
- The voice list comes from the `.pt` files in `app/voices/` and the default
  from `default_voice` in `kokorotts_config.json`.
- The widget drives `kokorotts-say`, so the server starts on first use and
  speech survives the card closing.
- It polls `http://127.0.0.1:8082/status` only while the card is open or
  known speech is playing; it starts no timers or processes while idle.
  Override the port with `omarchy bar set kokorotts.speech port <n>`.
- The BarWidget entry point uses `qs.Ui` `WidgetButton`/`PopupCard`, English
  catalogs under `i18n/`, and `Text.PlainText` for every string.

## CPU vs CUDA
The CUDA path (RTX 3060) is gated on `torch.cuda.is_available()` and requires
a CUDA torch wheel — see `requirements.txt`. Select device in Settings
(`auto`/`cpu`/`cuda`); `auto` resolves to cuda when available, else cpu.

## Design tokens
Hex/spacing values are explicit in `gui.py::DESIGN_TOKENS` so a local model
can't drift slightly off.

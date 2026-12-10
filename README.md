# Kokorotts

Offline text-to-speech for [Omarchy](https://omarchy.org) powered by
[Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M). Ships a PySide6
desktop app, an HTTP control server, the `kokorotts-say` CLI, and a Quickshell
bar widget that reads selections or the clipboard aloud.

No cloud APIs and no network calls during use.

## Install

### Omarchy / Arch Linux

```sh
git clone https://github.com/kushalmanshrestha789/TTS-omarchy.git
cd TTS-omarchy
bash install-omarchy.sh
```

The installer adds the native packages, builds a pinned Python venv, installs
`kokorotts`, `kokorotts-server` and `kokorotts-say` into `~/.local/bin`, adds
the desktop entry, and installs and enables the bar widget.

Already have the app? Add just the bar widget straight from GitHub:

```sh
omarchy plugin add https://github.com/kushalmanshrestha789/TTS-omarchy.git --enable
```

`omarchy plugin add` validates `manifest.json`, clones the plugin into
`~/.config/omarchy/plugins/kokorotts.speech`, and enables it in the bar's right
section. The widget is a thin client: install the app first so
`kokorotts-say` is on `PATH`.

### Model assets

The 312 MB Kokoro weights exceed GitHub's file limit and are not committed.
The app installs and the widget appears without them, but speech fails until
you add:

- `model/kokoro_english_s2.pth` and `model/config.json`
- the Kokoro Python package under `kikiri-tts/`

See [app/README.md](app/README.md) for exact steps.

### Windows

```bat
app\run.bat
```

or

```bat
python -m app.main
```

See [app/README.md](app/README.md) for the Windows setup.

## Bar widget

- **Left click** opens the card: Read selection, Read clipboard, Pause/Resume,
  Stop. **Right click** stops speech.
- The glyph mirrors the server: idle speaker, active speaker while speaking,
  pause symbol while paused.
- The widget calls `kokorotts-say`, so the server starts on first use and
  speech continues after the card closes.
- It polls `http://127.0.0.1:8082/status` only while the card is open or speech
  is playing, and starts no timers or processes while idle.
- Change the port: `omarchy bar set kokorotts.speech port 8083`.

Disable or re-enable the widget:

```sh
omarchy plugin enable kokorotts.speech --section right
```

## CLI

```sh
kokorotts-say speak "hello from Omarchy"
kokorotts-say speak --selection
kokorotts-say speak --clipboard
kokorotts-say stop
kokorotts-say pause
kokorotts-say resume
kokorotts-say status
kokorotts-say health
```

## Hotkeys

Add to `~/.config/hypr/bindings.lua`:

```lua
o.bind("SUPER + SHIFT + K", "Kokorotts TTS", "uwsm-app -- kokorotts")
o.bind("SUPER + ALT + S", "Kokorotts: read selection", "kokorotts-say speak --selection")
o.bind("SUPER + ALT + SHIFT + S", "Kokorotts: stop speech", "kokorotts-say stop")
```

## Layout

```
TTS-omarchy/
├── LICENSE              # MIT
├── manifest.json        # Omarchy plugin manifest (id: kokorotts.speech)
├── BarWidget.qml        # Quickshell bar widget and popup card
├── i18n/en.json         # widget strings
├── app/                 # PySide6 app, engine, server, CLI
├── model/               # weights (not committed)
├── kikiri-tts/          # Kokoro package (clone separately)
├── voices/              # custom voicepacks
├── tests/
├── install-omarchy.sh
├── start-gui.sh
├── run_server.sh
└── MEMORY.md            # progress notes
```

## Tests

```sh
python -m pytest tests -q
```

## License

[MIT](LICENSE)


#!/usr/bin/env bash
# Kokorotts installer for Omarchy / Arch Linux.
#
#   bash install-omarchy.sh
#
# What it does:
#   1. Installs the native packages Omarchy needs for audio, espeak and Qt.
#   2. Creates a local Python 3.12 venv in .venv (via uv when available).
#   3. Installs the Python dependencies (CPU or CUDA torch, auto-detected).
#   4. Installs `kokorotts`, `kokorotts-server` and `kokorotts-say` helpers
#      in ~/.local/bin plus a desktop entry for the Omarchy launcher.
#   5. Installs the Kokorotts bar widget plugin into the Omarchy shell and,
#      when the shell is running, enables it in the bar's right section.
#
# Environment overrides:
#   KOKOROTTS_TORCH=auto|cpu|cuda   torch wheel choice (default: auto)
#   KOKOROTTS_PYTHON=3.13           Python version for the venv (default: 3.12)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$ROOT/.venv"
PY="$VENV/bin/python"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

say()  { printf '\033[1;36m[kokorotts]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[kokorotts]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[kokorotts]\033[0m %s\n' "$*" >&2; exit 1; }

# -- sanity checks ----------------------------------------------------------
[[ $EUID -eq 0 ]] && die "Run this as your normal user, not root (sudo is used when needed)."
command -v pacman >/dev/null 2>&1 \
    || die "This installer targets Arch-based systems such as Omarchy."
[[ -f "$ROOT/app/main.py" ]] || die "Run this from the Kokorotts checkout."

say "Kokorotts — Omarchy / Arch Linux installer"
say "Project: $ROOT"

# -- native packages --------------------------------------------------------
PKGS=(python python-pip uv portaudio espeak-ng libsndfile wl-clipboard)
command -v pw-play >/dev/null 2>&1 || PKGS+=(pipewire)
command -v wpctl >/dev/null 2>&1 || PKGS+=(wireplumber)

missing=()
for pkg in "${PKGS[@]}"; do
    pacman -Qq "$pkg" >/dev/null 2>&1 || missing+=("$pkg")
done
if ((${#missing[@]})); then
    say "Installing system packages: ${missing[*]}"
    sudo pacman -S --needed --noconfirm "${missing[@]}"
else
    say "System packages already present."
fi

# -- python env -------------------------------------------------------------
PY_VERSION="${KOKOROTTS_PYTHON:-3.12}"

if command -v uv >/dev/null 2>&1; then
    say "Creating venv with uv (Python $PY_VERSION) at $VENV"
    uv venv --python "$PY_VERSION" "$VENV"
    PIP=(uv pip install --python "$PY")
else
    PYTHON_BIN="python3"
    if [[ -n "${KOKOROTTS_PYTHON:-}" ]] && command -v "$KOKOROTTS_PYTHON" >/dev/null 2>&1; then
        PYTHON_BIN="$KOKOROTTS_PYTHON"
    fi
    warn "uv not found; falling back to $PYTHON_BIN -m venv"
    "$PYTHON_BIN" -m venv "$VENV"
    "$PY" -m pip install --upgrade pip wheel
    PIP=("$PY" -m pip install)
fi
[[ -x "$PY" ]] || die "Python venv creation failed at $VENV"

# -- torch (CPU on non-NVIDIA machines to keep the install small) -----------
TORCH_MODE="${KOKOROTTS_TORCH:-auto}"
if [[ "$TORCH_MODE" == "auto" ]]; then
    if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi >/dev/null 2>&1; then
        TORCH_MODE="cuda"
    else
        TORCH_MODE="cpu"
    fi
fi
if [[ "$TORCH_MODE" == "cpu" ]]; then
    say "Installing CPU torch (set KOKOROTTS_TORCH=cuda to override)"
    "${PIP[@]}" torch --index-url https://download.pytorch.org/whl/cpu
else
    say "Installing default torch (CUDA-enabled wheel from PyPI)"
fi

# -- app dependencies -------------------------------------------------------
say "Installing Python dependencies from app/requirements.txt"
"${PIP[@]}" -r "$ROOT/app/requirements.txt"

# -- CLI/GUI wrappers -------------------------------------------------------
mkdir -p "$BIN_DIR" "$APP_DIR"

write_wrapper() {
    local path="$1" module="$2"
    cat >"$path" <<EOF
#!/usr/bin/env bash
cd "$ROOT" || exit 1
exec "$PY" -m $module "\$@"
EOF
    chmod +x "$path"
}

write_wrapper "$BIN_DIR/kokorotts" "app.main"
write_wrapper "$BIN_DIR/kokorotts-server" "app.server"
write_wrapper "$BIN_DIR/kokorotts-say" "app.cli"
say "Installed launchers: $BIN_DIR/kokorotts{,-server,-say}"

# -- desktop entry (Omarchy launcher) --------------------------------------
cat >"$APP_DIR/kokorotts.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Kokorotts
GenericName=Text to Speech
Comment=Offline Kokoro text-to-speech
Exec=$BIN_DIR/kokorotts
TryExec=$BIN_DIR/kokorotts
Icon=audio-x-generic
Terminal=false
Categories=AudioVideo;Audio;Utility;
Keywords=tts;speech;voice;kokoro;offline;
StartupNotify=false
StartupWMClass=kokorotts
EOF
command -v update-desktop-database >/dev/null 2>&1 \
    && update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
say "Installed desktop entry: $APP_DIR/kokorotts.desktop"

# -- Omarchy shell bar widget ----------------------------------------------
# The plugin manifest lives at the repo root so the same checkout also works
# with `omarchy plugin add https://github.com/kushalmanshrestha789/TTS-omarchy.git`.
PLUGIN_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/plugins/kokorotts.speech"
SHELL_JSON="${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/shell.json"

if [[ -f "$ROOT/manifest.json" && -f "$ROOT/BarWidget.qml" && -f "$ROOT/i18n/en.json" ]]; then
    if command -v omarchy >/dev/null 2>&1; then
        rm -rf "$PLUGIN_DIR"
        mkdir -p "$PLUGIN_DIR/i18n"
        cp "$ROOT/manifest.json" "$ROOT/BarWidget.qml" "$PLUGIN_DIR/"
        cp "$ROOT/i18n/en.json" "$PLUGIN_DIR/i18n/"
        if omarchy plugin validate "$PLUGIN_DIR" >/dev/null 2>&1; then
            say "Installed bar widget plugin: $PLUGIN_DIR"
            if grep -q "kokorotts.speech" "$SHELL_JSON" 2>/dev/null; then
                say "Kokorotts bar widget is already enabled."
            elif omarchy-shell shell rescanPlugins >/dev/null 2>&1 \
                && omarchy plugin enable kokorotts.speech --section right >/dev/null 2>&1; then
                say "Enabled the Kokorotts bar widget in the right section."
            else
                warn "Bar widget installed but not enabled (is omarchy-shell running?)"
                warn "Enable it later with: omarchy plugin enable kokorotts.speech --section right"
            fi
        else
            rm -rf "$PLUGIN_DIR"
            warn "Bar widget failed manifest validation; skipped installation."
        fi
    else
        warn "omarchy CLI not found; skipped bar widget installation."
    fi
fi

# -- asset check ------------------------------------------------------------
missing_assets=()
[[ -f "$ROOT/app/model/kokoro_english_s2.pth" ]] || missing_assets+=("app/model/kokoro_english_s2.pth")
[[ -f "$ROOT/app/model/config.json" ]] || missing_assets+=("app/model/config.json")
[[ -f "$ROOT/app/kikiri-tts/kokoro/__init__.py" ]] || missing_assets+=("app/kikiri-tts/kokoro/")
if ((${#missing_assets[@]})); then
    warn "Missing model assets (the app will not synthesize until they are added):"
    printf '  - %s\n' "${missing_assets[@]}" >&2
fi

# -- Omarchy hotkeys --------------------------------------------------------
UW=""
command -v uwsm-app >/dev/null 2>&1 && UW="uwsm-app -- "

cat <<EOF

Done. Launch from the Omarchy menu (Super + Space) or run:
  kokorotts            # GUI
  kokorotts-server     # HTTP control server on the configured port
  kokorotts-say speak "hello from Omarchy"
  kokorotts-say speak --selection
  kokorotts-say speak --selection --toggle
  kokorotts-say stop

The Kokorotts bar widget (speaker glyph) sits in the bar's right section:
left click opens its card (voice chips, read selection/clipboard/screen
area, pause, stop) and right click stops speech. Enable later with:
  omarchy plugin enable kokorotts.speech --section right

Optional hotkeys — add to ~/.config/hypr/bindings.lua:
  o.bind("SUPER + SHIFT + K", "Kokorotts TTS", "${UW}$BIN_DIR/kokorotts")
  o.bind("SUPER + ALT + S", "Kokorotts: read selection / stop", "$BIN_DIR/kokorotts-say speak --selection --toggle")
  o.bind("SUPER + ALT + PRINT", "Kokorotts: read screen area", "omarchy-capture-text && $BIN_DIR/kokorotts-say speak --clipboard")

Optional autostart of the server — add to ~/.config/hypr/autostart.lua:
  o.launch_on_start("$BIN_DIR/kokorotts-server")

The speak command starts the server on demand; first use loads the model
(CPU: ~30s). Audio plays through PipeWire; ducking uses wpctl (WirePlumber).
EOF

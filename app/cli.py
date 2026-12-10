"""Small CLI client for the Kokorotts control server (Omarchy-friendly).

Lets hotkeys and shell pipelines drive playback without the GUI:

    kokorotts-say speak "hello there"
    wl-paste | kokorotts-say speak
    kokorotts-say speak --selection      # highlighted text (wl-clipboard)
    kokorotts-say speak --clipboard --toggle   # stop if playing, else read
    kokorotts-say stop|pause|resume|status|health

If the server is not running it is started in the background automatically
(``--no-start`` disables that). Uses only the standard library.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PROJECT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PORT = 8082


def _base_url(explicit: str | None = None) -> str:
    if explicit:
        return explicit.rstrip("/")
    env = os.environ.get("KOKOROTTS_URL", "").strip()
    if env:
        return env.rstrip("/")
    port = DEFAULT_PORT
    try:
        from .server import _default_port

        port = _default_port()
    except Exception:  # noqa: BLE001
        try:
            from server import _default_port  # type: ignore[no-redef]

            port = _default_port()
        except Exception:  # noqa: BLE001
            pass
    return f"http://127.0.0.1:{port}"


def _request(
    method: str,
    path: str,
    payload: dict | None = None,
    base_url: str | None = None,
    timeout: float = 60.0,
) -> tuple[int, dict]:
    url = _base_url(base_url) + path
    data = None
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(body) if body else {})
    except HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(body) if body else {}
        except json.JSONDecodeError:
            parsed = {"error": body or str(exc)}
        return exc.code, parsed


def _ensure_server(base_url: str | None, no_start: bool) -> None:
    try:
        _request("GET", "/health", base_url=base_url, timeout=1.5)
        return
    except (URLError, OSError):
        pass
    if no_start:
        raise SystemExit("Kokorotts server is not running (use without --no-start to start it).")

    log_path = PROJECT_DIR / "kokorotts-server.log"
    try:
        log = open(log_path, "ab")  # noqa: SIM115
    except OSError:
        log = None  # type: ignore[assignment]
    try:
        subprocess.Popen(
            [sys.executable, "-m", "app.server"],
            cwd=str(PROJECT_DIR),
            stdin=subprocess.DEVNULL,
            stdout=log if log is not None else subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        if log is not None:
            log.close()

    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        time.sleep(0.2)
        try:
            _request("GET", "/health", base_url=base_url, timeout=1.5)
            return
        except (URLError, OSError):
            continue
    raise SystemExit(f"Kokorotts server failed to start (see {log_path}).")


def _read_clipboard(selection: bool) -> str:
    """Read the Wayland/X11 clipboard via wl-paste or xclip."""
    candidates = (
        [["wl-paste", "--primary"], ["xclip", "-o", "-selection", "primary"]]
        if selection
        else [
            ["wl-paste", "--no-newline"],
            ["wl-paste"],
            ["xclip", "-o", "-selection", "clipboard"],
        ]
    )
    for cmd in candidates:
        if shutil.which(cmd[0]) is None:
            continue
        try:
            out = subprocess.run(
                cmd, capture_output=True, text=True, timeout=5.0, check=True
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if out.strip():
            return out.strip()
    raise SystemExit("Could not read the clipboard — install wl-clipboard.")


def _gather_text(args: argparse.Namespace) -> str:
    if args.selection:
        return _read_clipboard(selection=True)
    if args.clipboard:
        return _read_clipboard(selection=False)
    text = " ".join(args.text).strip()
    if text:
        return text
    if not sys.stdin.isatty():
        return sys.stdin.read().strip()
    return ""


def _is_active(base_url: str | None) -> bool:
    """True when the server reports speech playing or paused."""
    try:
        status, body = _request("GET", "/status", base_url=base_url, timeout=1.0)
    except (URLError, OSError):
        return False
    if status != 200 or not isinstance(body, dict):
        return False
    return bool(body.get("playing") or body.get("paused"))


def _cmd_speak(args: argparse.Namespace) -> int:
    if args.toggle and _is_active(args.url):
        status, body = _request("GET", "/stop", base_url=args.url, timeout=10.0)
        print(json.dumps(body, ensure_ascii=False))
        return 0 if status == 200 else 1
    text = _gather_text(args)
    if not text:
        print("No text given (pass arguments, pipe stdin, or use --selection/--clipboard).",
              file=sys.stderr)
        return 2
    payload: dict = {"text": text}
    if args.voice:
        payload["voice"] = args.voice
    if args.speed is not None:
        payload["speed"] = args.speed
    if args.volume is not None:
        payload["volume"] = args.volume
    _ensure_server(args.url, args.no_start)
    status, body = _request("POST", "/speak", payload, base_url=args.url, timeout=120.0)
    print(json.dumps(body, ensure_ascii=False))
    return 0 if status == 200 else 1


def _cmd_simple(args: argparse.Namespace, path: str) -> int:
    try:
        status, body = _request("GET", path, base_url=args.url, timeout=10.0)
    except (URLError, OSError) as exc:
        print(f"Kokorotts server unreachable: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(body, ensure_ascii=False))
    return 0 if status == 200 else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kokorotts-say",
        description="Drive the Kokorotts TTS server from a terminal or hotkey.",
    )
    parser.add_argument(
        "--url", help="server base URL (default: KOKOROTTS_URL or configured port)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    speak = sub.add_parser("speak", help="queue text for synthesis + playback")
    speak.add_argument("text", nargs="*", help="text to speak (else stdin)")
    speak.add_argument("--voice", help="voicepack name, e.g. af_heart")
    speak.add_argument("--speed", type=float, help="0.5 - 2.0")
    speak.add_argument("--volume", type=float, help="0.0 - 1.0")
    speak.add_argument("--selection", action="store_true",
                       help="speak the highlighted (primary) selection")
    speak.add_argument("--clipboard", action="store_true",
                       help="speak the clipboard")
    speak.add_argument("--toggle", action="store_true",
                       help="stop current speech if playing, otherwise speak")
    speak.add_argument("--no-start", action="store_true",
                       help="do not auto-start the server")
    speak.set_defaults(func=_cmd_speak)

    for name, path, help_text in (
        ("stop", "/stop", "stop speech and clear the queue"),
        ("pause", "/pause", "pause playback"),
        ("resume", "/resume", "resume playback"),
        ("status", "/status", "print server/speech status"),
        ("health", "/health", "check that the server is up"),
    ):
        cmd = sub.add_parser(name, help=help_text)
        cmd.set_defaults(func=lambda a, p=path: _cmd_simple(a, p))

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

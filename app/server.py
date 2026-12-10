"""HTTP control server for Kokorotts.

Ported from the TTS_App mechanism: a small stdlib HTTP server exposing
speech control endpoints so external clients (GUI, subtitles, watchers) can
drive playback. Endpoints match the TTS_App contract:

    GET  /health      -> {"status": "ok"}
    GET  /status      -> speech manager status dict
    GET  /voices      -> {"voices": [..], "default": ..}
    GET  /playing     -> bool
    GET  /pause       -> paused
    GET  /resume      -> resumed
    GET  /stop        -> stopped
    GET  /speak?text=..&voice=..&speed=..&volume=.. -> queued
    POST /speak {"text": .., "voice": .., "speed": .., "volume": ..} -> queued

POST exists so long texts/subtitles are not limited by URL length (~2KB).
The SpeechManager runs its own generation + playback threads, so this
server never blocks on synthesis.
"""

from __future__ import annotations

import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .speech_manager import SpeechManager  # type: ignore[import-not-found]

logger = logging.getLogger("kokorotts.server")

# Shared manager instance, created on first request (lazy, single instance).
_MANAGER: SpeechManager | None = None

MAX_TEXT_CHARS = 20000


def get_manager() -> SpeechManager:
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = SpeechManager()
    return _MANAGER


class Handler(BaseHTTPRequestHandler):
    server_version = "Kokorotts/1.0"
    # HTTP/1.1 keep-alive: status pollers reuse one connection instead of
    # churning a new socket per request (TIME_WAIT pileup).
    protocol_version = "HTTP/1.1"

    def _send(self, code: int, payload) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:  # noqa: D401
        msg = format % args
        # High-frequency poll endpoints stay at DEBUG so tight client
        # loops (e.g. /status every ~100ms) don't drown the log.
        if any(p in msg for p in ("/health", "/status", "/playing")):
            logger.debug("%s - %s", self.address_string(), msg)
        else:
            logger.info("%s - %s", self.address_string(), msg)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path.lower()
        params = parse_qs(parsed.query)
        manager = get_manager()

        if path == "/health":
            self._send(200, {"status": "ok"})
        elif path == "/status":
            self._send(200, manager.status())
        elif path == "/voices":
            self._send(200, manager.voices_info())
        elif path == "/playing":
            self._send(200, {"playing": manager.is_playing()})
        elif path == "/pause":
            manager.pause()
            self._send(200, {"paused": True})
        elif path == "/resume":
            manager.resume()
            self._send(200, {"resumed": True})
        elif path == "/stop":
            manager.stop()
            self._send(200, {"stopped": True})
        elif path == "/speak":
            text = params.get("text", [""])[0]
            voice = params.get("voice", [None])[0]
            speed = _parse_float(params.get("speed"))
            volume = _parse_float(params.get("volume"))
            self._handle_speak(manager, text, voice, speed, volume)
        else:
            self._send(404, {"error": "not found", "path": path})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path.lower()
        if path != "/speak":
            self._send(404, {"error": "not found", "path": path})
            return
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 1_000_000:
            self._send(400, {"error": "missing or oversized body"})
            return
        try:
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            self._send(400, {"error": "invalid JSON body"})
            return
        if not isinstance(data, dict):
            self._send(400, {"error": "JSON body must be an object"})
            return
        self._handle_speak(
            get_manager(),
            data.get("text", ""),
            data.get("voice"),
            _coerce_float(data.get("speed")),
            _coerce_float(data.get("volume")),
        )

    def _handle_speak(self, manager, text, voice, speed, volume) -> None:
        if not isinstance(text, str) or not text.strip():
            self._send(400, {"error": "text is required"})
            return
        if len(text) > MAX_TEXT_CHARS:
            self._send(400, {"error": f"text exceeds {MAX_TEXT_CHARS} chars"})
            return
        try:
            chunks = manager.speak(text, voice=voice, speed=speed, volume=volume)
        except ValueError as exc:
            self._send(400, {"error": str(exc)})
            return
        except Exception as exc:  # noqa: BLE001
            logger.error("speak failed: %s", exc)
            self._send(500, {"error": str(exc)})
            return
        self._send(200, {"queued": True, "chunks": chunks, "text_len": len(text)})


def _parse_float(values) -> float | None:
    if not values:
        return None
    return _coerce_float(values[0])


def _coerce_float(value) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _default_port() -> int:
    """Config file port, else KOKOROTTS_PORT env, else 8082."""
    import os

    try:
        from pathlib import Path as _Path

        cfg = _Path(__file__).resolve().parent.parent / "kokorotts_config.json"
        if cfg.is_file():
            data = json.loads(cfg.read_text(encoding="utf-8"))
            port = int(data.get("port", 8082))
            if 1 <= port <= 65535:
                return port
    except Exception:  # noqa: BLE001
        pass
    try:
        port = int(os.environ.get("KOKOROTTS_PORT", "") or 0)
        if 1 <= port <= 65535:
            return port
    except ValueError:
        pass
    return 8082


def run(port: int = 8082) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.allow_reuse_address = True
    server.daemon_threads = True
    logger.info("Kokorotts server listening on http://127.0.0.1:%d", port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    _port = _default_port()
    _argv = sys.argv[1:]
    if "--port" in _argv:
        try:
            _port = int(_argv[_argv.index("--port") + 1])
        except (IndexError, ValueError):
            print("usage: python -m app.server [--port N]", file=sys.stderr)
            raise SystemExit(2)
    run(_port)

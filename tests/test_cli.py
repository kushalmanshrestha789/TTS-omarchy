"""CLI tests for the toggle behavior (no server, no audio)."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import cli  # type: ignore[import-not-found]  # noqa: E402


def _speak_args(**overrides):
    base = {
        "text": [],
        "selection": False,
        "clipboard": True,
        "voice": None,
        "speed": None,
        "volume": None,
        "toggle": True,
        "url": None,
        "no_start": False,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


def test_toggle_stops_when_playing(monkeypatch):
    calls = []

    def fake_request(method, path, payload=None, base_url=None, timeout=60.0):
        calls.append((method, path))
        if path == "/status":
            return 200, {"playing": True, "paused": False}
        if path == "/stop":
            return 200, {"stopped": True}
        raise AssertionError(f"unexpected request: {path}")

    monkeypatch.setattr(cli, "_request", fake_request)
    monkeypatch.setattr(cli, "_gather_text", lambda args: "unused")

    assert cli._cmd_speak(_speak_args()) == 0
    assert calls == [("GET", "/status"), ("GET", "/stop")]


def test_toggle_speaks_when_idle(monkeypatch):
    calls = []

    def fake_request(method, path, payload=None, base_url=None, timeout=60.0):
        calls.append((method, path))
        if path == "/status":
            return 200, {"playing": False, "paused": False}
        if path == "/speak":
            return 200, {"queued": True}
        raise AssertionError(f"unexpected request: {path}")

    monkeypatch.setattr(cli, "_request", fake_request)
    monkeypatch.setattr(cli, "_ensure_server", lambda url, no_start: None)
    monkeypatch.setattr(cli, "_gather_text", lambda args: "hello")

    assert cli._cmd_speak(_speak_args()) == 0
    assert calls == [("GET", "/status"), ("POST", "/speak")]

"""Kokorotts entry point.

Sets sys.path + offline env, self-checks assets, then launches the GUI.
Run via app/run.bat or `python -m app.main`.
"""

from __future__ import annotations

import os
import logging

from PySide6.QtWidgets import QMessageBox  # type: ignore[unresolved-import]
from .engine import KokoroEngine, KokoroEngineError  # type: ignore[import-not-found]
from .settings import Settings  # type: ignore[import-not-found]
from .gui import MainWindow  # type: ignore[import-not-found]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("kokorotts.main")


def resolve_device(preferred: str) -> str:
    """Resolve 'auto' to cuda/cpu; return the literal string."""
    if preferred != "auto":
        return preferred
    try:
        import torch  # type: ignore[import-not-found]

        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:  # noqa: BLE001
        return "cpu"


def main() -> int:
    # Offline env before anything touches transformers/huggingface_hub.
    settings = Settings.load()
    if settings.offline:
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

    device = resolve_device(settings.device)
    engine = KokoroEngine(device=device, offline=settings.offline)

    missing = engine.check_assets()
    if missing:
        logger.warning("Missing/invalid assets: %s", ", ".join(missing))

    try:
        from PySide6.QtWidgets import QApplication  # type: ignore[unresolved-import]

        app = QApplication()
        app.setApplicationName("Kokorotts")
        app.setApplicationDisplayName("Kokorotts")
        # Wayland/Hyprland app_id — matches the Omarchy .desktop entry.
        app.setDesktopFileName("kokorotts")
        window = MainWindow(engine, settings)
        if missing:
            QMessageBox.warning(
                window,
                "Kokorotts — missing assets",
                "Some assets are missing or invalid:\n• "
                + "\n• ".join(missing)
                + "\n\nSee Settings / README for setup.",
            )
        window.show()
        window.raise_()
        window.activateWindow()
        return app.exec()
    except KokoroEngineError as exc:
        logger.error("Engine error: %s", exc)
        QMessageBox.critical(None, "Kokorotts", str(exc))
        return 1
    except Exception as exc:  # noqa: BLE001
        logger.error("Fatal: %s", exc)
        QMessageBox.critical(None, "Kokorotts", f"Fatal error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""VBAP Studio Desktop Entry Point — High-DPI PyQt6 GUI (no console required)."""

from __future__ import annotations

import ctypes
import sys
import traceback
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CRASH_LOG_PATH = BASE_DIR / "logs" / "gui_crash.log"
ICO_PATH = BASE_DIR / "assets" / "vbap_studio.ico"


def _set_windows_app_id() -> None:
    """Bind a dedicated Windows Taskbar AppUserModelID so custom icon & pinning work cleanly."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VBAP.Studio.MacroConsole.2")
    except Exception:
        pass


def _record_crash(exc_type, exc_value, exc_tb) -> Path:
    CRASH_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with CRASH_LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(f"\n=== [{ts}] UNHANDLED GUI EXCEPTION ===\n{tb_text}\n")
    return CRASH_LOG_PATH


def _show_fatal_box(title: str, message: str) -> None:
    if sys.platform == "win32":
        try:
            # MB_OK | MB_ICONERROR
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
            return
        except Exception:
            pass
    sys.stderr.write(f"{title}: {message}\n")


def _install_crash_hook() -> None:
    def _hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        log_path = _record_crash(exc_type, exc_value, exc_tb)
        _show_fatal_box(
            "VBAP Studio — Lỗi khởi chạy",
            f"Đã xảy ra lỗi không mong đợi:\n{exc_type.__name__}: {exc_value}\n\nChi tiết đã lưu tại:\n{log_path}",
        )

    sys.excepthook = _hook


def main() -> int:
    _install_crash_hook()
    _set_windows_app_id()

    from PyQt6.QtWidgets import QApplication

    from config import load_config
    from ui.icons import ensure_ico_file, make_app_icon
    from ui.main_window import VBAPStudioWindow
    from ui.theme import apply_app_font, configure_high_dpi

    configure_high_dpi()
    app = QApplication(sys.argv)
    app.setApplicationName("VBAP Studio")
    app.setOrganizationName("VBAP")
    app.setStyle("Fusion")
    apply_app_font(app)
    app.setWindowIcon(make_app_icon())

    if not ICO_PATH.exists():
        try:
            ensure_ico_file(ICO_PATH)
        except Exception:
            pass

    cfg = load_config()
    window = VBAPStudioWindow(cfg)
    window.show()
    window.raise_()
    window.activateWindow()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

"""Automated verification tests for VBAP Studio PyQt6 UI, WCAG contrast, and zero-terminal launchers."""

from __future__ import annotations

import os
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from config import AppConfig
from hupsms_client import OTPService
from macro_runner import EmulatorJobState
from mumu_controller import MuMuInstance
from ui.icons import make_app_icon, make_icon
from ui.main_window import VBAPStudioWindow
from ui.theme import DARK_TOKENS, LIGHT_TOKENS, ThemeTokens, build_stylesheet
from ui.widgets import classify_phase_style

ROOT = Path(__file__).resolve().parent.parent


def _relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_ratio(fg: str, bg: str) -> float:
    l1 = _relative_luminance(fg)
    l2 = _relative_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


class TestVBAPStudioGUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _make_cfg(self) -> AppConfig:
        return AppConfig(
            api_key=os.getenv("TEST_GUI_DUMMY_KEY", ""),
            base_url="https://hupsms.com",
            adb_path="adb.exe",
            mumu_manager_path="MuMuManager.exe",
            default_instance="vbap1",
            default_fullname="ngochuong",
            default_dob="13/02/2000",
            default_password=os.getenv("TEST_GUI_DUMMY_PW", ""),
            default_company="Doanh Nghiệp Khác",
            default_location="Hà Nội",
            default_target_user="giahoai",
            default_corn_amount=20,
        )

    def test_01_wcag_aa_contrast_both_themes(self) -> None:
        """All primary, secondary, muted text and CTA labels must meet WCAG AA >= 4.5:1."""
        for tokens in (DARK_TOKENS, LIGHT_TOKENS):
            self.assertGreaterEqual(_contrast_ratio(tokens.text_primary, tokens.bg_canvas), 4.5, tokens.name)
            self.assertGreaterEqual(_contrast_ratio(tokens.text_primary, tokens.bg_card), 4.5, tokens.name)
            self.assertGreaterEqual(_contrast_ratio(tokens.text_secondary, tokens.bg_card), 4.5, tokens.name)
            self.assertGreaterEqual(_contrast_ratio(tokens.text_muted, tokens.bg_card), 4.5, tokens.name)
            self.assertGreaterEqual(_contrast_ratio(tokens.on_accent, tokens.accent), 4.5, tokens.name)
            self.assertGreaterEqual(_contrast_ratio(tokens.log_text, tokens.log_bg), 7.0, tokens.name)

    def test_02_svg_icon_engine_renders_crisp_non_null_icons(self) -> None:
        app_icon = make_app_icon()
        self.assertFalse(app_icon.isNull())
        for name in ("play", "stop", "refresh", "scan", "wallet", "cpu", "bolt", "key", "terminal", "sun", "moon"):
            ic = make_icon(name, DARK_TOKENS.accent, size=16, dpr=2.0)
            self.assertFalse(ic.isNull(), f"Icon {name} failed to render")

    def test_03_window_instantiates_builds_config_and_switches_themes(self) -> None:
        win = VBAPStudioWindow(self._make_cfg(), auto_connect=False)
        try:
            # Verify design tokens compile to clean non-empty stylesheet
            qss = build_stylesheet(DARK_TOKENS, win.ui_font, win.mono_font)
            self.assertIn("#0F172A", qss)
            self.assertIn("#22C55E", qss)

            # Simulate MuMu fleet & HupSMS service load
            instances = [
                MuMuInstance(index=0, name="vbap1", adb_host="127.0.0.1", adb_port=16384, is_started=True),
                MuMuInstance(index=1, name="vbap2", adb_host="127.0.0.1", adb_port=16416, is_started=True),
                MuMuInstance(index=2, name="vbap3", adb_host="127.0.0.1", adb_port=None, is_started=False),
            ]
            win._rebuild_mumu_chips(instances)
            checked = win._get_checked_instances()
            self.assertEqual([i.name for i in checked], ["vbap1", "vbap2"])
            self.assertIn("2 máy", win.btn_run_macro.text())

            # Uncheck one running chip
            win.mumu_chips["vbap2"].setChecked(False)
            self.assertEqual([i.name for i in win._get_checked_instances()], ["vbap1"])

            # Load services and filter
            services = [
                OTPService(id=180205, name="VBAP", price=1200, server="sv1", timeout_minutes=3),
                OTPService(id=999, name="OtherApp", price=500, server="sv2", timeout_minutes=3),
            ]
            win._on_services_loaded(services)
            svc = win._get_selected_service()
            self.assertIsNotNone(svc)
            assert svc is not None
            self.assertEqual(svc.id, 180205)

            # SmartMacroConfig builder parity
            smart_cfg = win._build_smart_macro_config()
            self.assertEqual(smart_cfg.display_name, "ngochuong")
            self.assertEqual(smart_cfg.company, "Doanh Nghiệp Khác")
            self.assertEqual(smart_cfg.location, "Hà Nội")
            self.assertEqual(smart_cfg.target_user, "giahoai")
            self.assertEqual(smart_cfg.corn_amount, 20)
            self.assertTrue(smart_cfg.logout_and_recreate)

            # Live table updates & status badge classification
            st = EmulatorJobState(
                instance=instances[0],
                phase="Pha 5: Thả 20 bắp...",
                phone="0912345678",
                otp="482910",
                note="Đang xác minh counter",
            )
            win._apply_job_state_row(st)
            self.assertEqual(win.table_stack.currentIndex(), 1)
            self.assertEqual(win.table.rowCount(), 1)
            self.assertEqual(win.table.item(0, 2).text(), "0912345678")
            self.assertEqual(win.table.item(0, 3).text(), "482910")

            # Log filtering
            win._append_log_line("Đã mua số 0912345678")
            win._append_log_line("LỖI kết nối thử")
            win._on_log_filter_changed("error")
            self.assertIn("LỖI kết nối thử", win.txt_log.toPlainText())
            self.assertNotIn("Đã mua số", win.txt_log.toPlainText())

            # Theme toggle Dark -> Light -> Dark
            self.assertTrue(win.tokens.is_dark)
            win._toggle_theme()
            self.assertFalse(win.tokens.is_dark)
            win._toggle_theme()
            self.assertTrue(win.tokens.is_dark)

            # Phase symbol classification (never color-only)
            sym_ok, _, _ = classify_phase_style("XONG Smart Macro", False, True, DARK_TOKENS)
            sym_err, _, _ = classify_phase_style("LỖI API", True, False, DARK_TOKENS)
            sym_wait, _, _ = classify_phase_style("Chờ kho số 15s...", False, False, DARK_TOKENS)
            self.assertEqual(sym_ok, "✓")
            self.assertEqual(sym_err, "✕")
            self.assertEqual(sym_wait, "◷")
        finally:
            win.close()

    def test_04_zero_terminal_launchers_exist_and_use_pythonw(self) -> None:
        bat = (ROOT / "run_tool.bat").read_text(encoding="utf-8")
        vbs = (ROOT / "VBAP_Studio.vbs").read_text(encoding="utf-8")
        pyw = (ROOT / "VBAP_Studio.pyw").read_text(encoding="utf-8")

        self.assertIn("pythonw.exe", bat)
        self.assertIn("start \"\"", bat)
        self.assertNotIn("if errorlevel 1 pause", bat)

        self.assertIn("pythonw.exe", vbs)
        self.assertIn(", 1, False", vbs)
        self.assertNotIn("shell.Exec", vbs)

        self.assertIn("from gui import main", pyw)


if __name__ == "__main__":
    unittest.main()

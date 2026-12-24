"""Design tokens, WCAG-checked Dark/Light QSS theme generator, and Windows HiDPI/DWM helpers.

Tokens stay aligned with `design-system/vbap-studio/tokens.json` generated via UI/UX Pro Max.
"""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PyQt6.QtWidgets import QApplication, QWidget

from ui.icons import ensure_chrome_svgs

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"


@dataclass(frozen=True)
class ThemeTokens:
    name: str
    is_dark: bool
    # Core surfaces
    bg_canvas: str
    bg_header: str
    bg_card: str
    bg_card_alt: str
    bg_input: str
    bg_input_hover: str
    bg_muted: str
    bg_elevated: str
    # Text hierarchy (all normal text >= 4.5:1 against its surface)
    text_primary: str
    text_secondary: str
    text_muted: str
    text_disabled: str
    # Borders & focus rings
    border_subtle: str
    border_default: str
    border_strong: str
    focus_ring: str
    # Primary CTA / Accent (Emerald)
    accent: str
    accent_hover: str
    accent_pressed: str
    accent_soft_bg: str
    accent_soft_border: str
    on_accent: str
    # Semantic statuses
    info: str
    info_soft_bg: str
    info_soft_border: str
    warning: str
    warning_soft_bg: str
    warning_soft_border: str
    danger: str
    danger_hover: str
    danger_pressed: str
    danger_soft_bg: str
    danger_soft_border: str
    on_danger: str
    # Log syntax colors
    log_bg: str
    log_ts: str
    log_text: str
    log_success: str
    log_info: str
    log_warn: str
    log_error: str
    # Scrollbar
    scroll_handle: str
    scroll_handle_hover: str


# Synchronized with design-system/vbap-studio/MASTER.md & tokens.json
DARK_TOKENS = ThemeTokens(
    name="dark",
    is_dark=True,
    bg_canvas="#0F172A",
    bg_header="#131C2E",
    bg_card="#1B2336",
    bg_card_alt="#162033",
    bg_input="#0F172A",
    bg_input_hover="#162238",
    bg_muted="#272F42",
    bg_elevated="#243047",
    text_primary="#F8FAFC",      # 15.8:1 on #0F172A / 13.7:1 on #1B2336
    text_secondary="#CBD5E1",    # 11.4:1 on #0F172A / 9.8:1 on #1B2336
    text_muted="#94A3B8",        # 6.4:1 on #0F172A / 5.5:1 on #1B2336
    text_disabled="#64748B",
    border_subtle="#253248",
    border_default="#334155",
    border_strong="#475569",
    focus_ring="#38BDF8",
    accent="#22C55E",
    accent_hover="#16A34A",
    accent_pressed="#15803D",
    accent_soft_bg="#122B24",
    accent_soft_border="#1E5C42",
    on_accent="#052E16",         # 7.9:1 on #22C55E
    info="#38BDF8",
    info_soft_bg="#10253A",
    info_soft_border="#1D4E73",
    warning="#F59E0B",
    warning_soft_bg="#2B2110",
    warning_soft_border="#6B4A14",
    danger="#EF4444",
    danger_hover="#DC2626",
    danger_pressed="#B91C1C",
    danger_soft_bg="#2F161D",
    danger_soft_border="#7F1D1D",
    on_danger="#FFFFFF",
    log_bg="#0B1120",
    log_ts="#64748B",
    log_text="#E2E8F0",
    log_success="#4ADE80",
    log_info="#38BDF8",
    log_warn="#FBBF24",
    log_error="#F87171",
    scroll_handle="#334155",
    scroll_handle_hover="#475569",
)

LIGHT_TOKENS = ThemeTokens(
    name="light",
    is_dark=False,
    bg_canvas="#F1F5F9",
    bg_header="#FFFFFF",
    bg_card="#FFFFFF",
    bg_card_alt="#F8FAFC",
    bg_input="#F8FAFC",
    bg_input_hover="#FFFFFF",
    bg_muted="#E2E8F0",
    bg_elevated="#F1F5F9",
    text_primary="#0F172A",      # 17.8:1 on #FFFFFF
    text_secondary="#334155",    # 10.6:1 on #FFFFFF
    text_muted="#475569",        # 7.5:1 on #FFFFFF
    text_disabled="#94A3B8",
    border_subtle="#E2E8F0",
    border_default="#CBD5E1",
    border_strong="#94A3B8",
    focus_ring="#0284C7",
    accent="#15803D",
    accent_hover="#166534",
    accent_pressed="#14532D",
    accent_soft_bg="#DCFCE7",
    accent_soft_border="#86EFAC",
    on_accent="#FFFFFF",         # 5.02:1 on #15803D (WCAG AA pass)
    info="#0284C7",
    info_soft_bg="#E0F2FE",
    info_soft_border="#7DD3FC",
    warning="#B45309",
    warning_soft_bg="#FEF3C7",
    warning_soft_border="#FCD34D",
    danger="#DC2626",
    danger_hover="#B91C1C",
    danger_pressed="#991B1B",
    danger_soft_bg="#FEE2E2",
    danger_soft_border="#FCA5A5",
    on_danger="#FFFFFF",
    log_bg="#0F172A",
    log_ts="#64748B",
    log_text="#E2E8F0",
    log_success="#4ADE80",
    log_info="#38BDF8",
    log_warn="#FBBF24",
    log_error="#F87171",
    scroll_handle="#CBD5E1",
    scroll_handle_hover="#94A3B8",
)


def configure_high_dpi() -> None:
    """Enable native Per-Monitor V2 DPI awareness before QApplication creation (zero blur on 125%/150%/200%)."""
    if sys.platform == "win32":
        try:
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                pass
    # Prevent Qt from rounding 150% -> 200% or 100%, keeping native fractional clarity
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )


def apply_win11_titlebar_theme(widget: QWidget, is_dark: bool) -> None:
    """Apply native Windows 10/11 dark or light title bar via DWMWA_USE_IMMERSIVE_DARK_MODE."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        dwm = ctypes.windll.dwmapi
        value = ctypes.c_int(1 if is_dark else 0)
        # Attribute 20 (Win11 / Win10 2004+) with fallback to 19 (older Win10)
        hr = dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
        if hr != 0:
            dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(value), ctypes.sizeof(value))
        # Optional subtle border/caption tint on Windows 11 Build 22000+
        # DWMWA_CAPTION_COLOR = 35 (COLORREF = 0x00BBGGRR)
        caption_bgr = 0x002E1C13 if is_dark else 0x00FFFFFF
        c_val = ctypes.c_int(caption_bgr)
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(c_val), ctypes.sizeof(c_val))
    except Exception:
        pass


def pick_ui_font_family() -> str:
    """Choose the sharpest available Vietnamese-friendly sans-serif font on Windows."""
    fams = set(QFontDatabase.families())
    for candidate in (
        "Plus Jakarta Sans",
        "Segoe UI Variable Text",
        "Segoe UI Variable",
        "Inter",
        "Be Vietnam Pro",
        "Segoe UI",
    ):
        if candidate in fams:
            return candidate
    return "Segoe UI"


def pick_mono_font_family() -> str:
    """Choose the sharpest monospace font for tabular numbers, phone/OTP codes, and logs."""
    fams = set(QFontDatabase.families())
    for candidate in (
        "Cascadia Mono",
        "JetBrains Mono",
        "Cascadia Code",
        "Consolas",
    ):
        if candidate in fams:
            return candidate
    return "Consolas"


def apply_app_font(app: QApplication) -> tuple[str, str]:
    ui_fam = pick_ui_font_family()
    mono_fam = pick_mono_font_family()
    font = QFont(ui_fam, 9)
    font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
    app.setFont(font)
    return ui_fam, mono_fam


def build_palette(t: ThemeTokens) -> QPalette:
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(t.bg_canvas))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(t.text_primary))
    pal.setColor(QPalette.ColorRole.Base, QColor(t.bg_input))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(t.bg_card_alt))
    pal.setColor(QPalette.ColorRole.Text, QColor(t.text_primary))
    pal.setColor(QPalette.ColorRole.Button, QColor(t.bg_muted))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(t.text_primary))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(t.accent))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(t.on_accent))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(t.text_muted))
    return pal


def build_stylesheet(t: ThemeTokens, ui_font: str, mono_font: str) -> str:
    """Compile complete semantic Qt Style Sheet from ThemeTokens (density 8/10, 4/8px spacing rhythm)."""
    svgs = ensure_chrome_svgs(ASSETS_DIR)
    check_svg = svgs["check_on_dark"] if t.is_dark else svgs["check_on_light"]
    chev_down = svgs["chevron_down_dark"] if t.is_dark else svgs["chevron_down_light"]
    chev_up = svgs["chevron_up_dark"] if t.is_dark else svgs["chevron_up_light"]
    check_bg = t.accent
    check_border = t.accent
    return f"""
    /* === GLOBAL BASE === */
    QMainWindow, QDialog {{
        background-color: {t.bg_canvas};
        color: {t.text_primary};
        font-family: "{ui_font}", "Segoe UI", sans-serif;
        font-size: 13px;
    }}
    QWidget {{
        color: {t.text_primary};
        font-family: "{ui_font}", "Segoe UI", sans-serif;
    }}
    QToolTip {{
        background-color: {t.bg_elevated};
        color: {t.text_primary};
        border: 1px solid {t.border_strong};
        border-radius: 6px;
        padding: 5px 8px;
        font-size: 12px;
    }}

    /* === STRUCTURAL SURFACES === */
    #TopHeader {{
        background-color: {t.bg_header};
        border-bottom: 1px solid {t.border_subtle};
    }}
    #BrandTitle {{
        font-size: 15px;
        font-weight: 700;
        color: {t.text_primary};
        letter-spacing: -0.2px;
    }}
    #BrandBadge {{
        background-color: {t.accent_soft_bg};
        color: {t.accent};
        border: 1px solid {t.accent_soft_border};
        border-radius: 9px;
        padding: 2px 8px;
        font-size: 10.5px;
        font-weight: 600;
    }}
    #CommandDeck {{
        background-color: {t.bg_card};
        border: 1px solid {t.border_subtle};
        border-radius: 12px;
    }}
    #PanelCard {{
        background-color: {t.bg_card};
        border: 1px solid {t.border_subtle};
        border-radius: 12px;
    }}
    #SubCard {{
        background-color: {t.bg_card_alt};
        border: 1px solid {t.border_subtle};
        border-radius: 9px;
    }}
    #SectionEyebrow {{
        color: {t.text_muted};
        font-size: 10.5px;
        font-weight: 700;
        letter-spacing: 0.7px;
    }}
    #SectionTitle {{
        color: {t.text_primary};
        font-size: 13px;
        font-weight: 700;
    }}
    #MutedHint {{
        color: {t.text_muted};
        font-size: 11.5px;
    }}
    #AccentHint {{
        color: {t.accent};
        font-size: 11.5px;
        font-weight: 500;
    }}
    #Divider {{
        background-color: {t.border_subtle};
        max-height: 1px;
        min-height: 1px;
    }}
    #VDivider {{
        background-color: {t.border_subtle};
        max-width: 1px;
        min-width: 1px;
    }}

    /* === KPI TELEMETRY PILLS === */
    #KpiPill {{
        background-color: {t.bg_card};
        border: 1px solid {t.border_subtle};
        border-radius: 8px;
    }}
    #KpiPillLabel {{
        color: {t.text_muted};
        font-size: 11px;
        font-weight: 500;
    }}
    #KpiPillValue {{
        color: {t.text_primary};
        font-family: "{mono_font}", Consolas, monospace;
        font-size: 12.5px;
        font-weight: 700;
    }}
    #KpiPillValueAccent {{
        color: {t.accent};
        font-family: "{mono_font}", Consolas, monospace;
        font-size: 13px;
        font-weight: 700;
    }}
    #SummaryBadge {{
        background-color: {t.bg_card_alt};
        border: 1px solid {t.border_subtle};
        border-radius: 8px;
        padding: 4px 10px;
        color: {t.text_secondary};
        font-size: 11.5px;
        font-weight: 500;
    }}

    /* === EMULATOR CHIPS === */
    QPushButton#EmulatorChip {{
        background-color: {t.bg_card_alt};
        color: {t.text_secondary};
        border: 1px solid {t.border_default};
        border-radius: 8px;
        padding: 4px 10px;
        font-size: 12px;
        font-weight: 600;
        text-align: left;
    }}
    QPushButton#EmulatorChip:hover {{
        background-color: {t.bg_elevated};
        border-color: {t.border_strong};
        color: {t.text_primary};
    }}
    QPushButton#EmulatorChip:checked {{
        background-color: {t.accent_soft_bg};
        color: {t.text_primary};
        border: 1px solid {t.accent};
    }}
    QPushButton#EmulatorChip:disabled {{
        background-color: {t.bg_canvas};
        color: {t.text_disabled};
        border: 1px dashed {t.border_subtle};
    }}
    QPushButton#EmulatorChip:focus {{
        border: 1.5px solid {t.focus_ring};
    }}

    /* === BUTTONS (Primary / Danger / Secondary / Ghost / Icon) === */
    QPushButton {{
        background-color: {t.bg_muted};
        color: {t.text_primary};
        border: 1px solid {t.border_default};
        border-radius: 8px;
        padding: 6px 12px;
        font-size: 12.5px;
        font-weight: 600;
    }}
    QPushButton:hover {{
        background-color: {t.bg_elevated};
        border-color: {t.border_strong};
    }}
    QPushButton:pressed {{
        background-color: {t.bg_card_alt};
    }}
    QPushButton:disabled {{
        background-color: {t.bg_card_alt};
        color: {t.text_disabled};
        border-color: {t.border_subtle};
    }}
    QPushButton:focus {{
        border: 1.5px solid {t.focus_ring};
    }}

    QPushButton#PrimaryCTA {{
        background-color: {t.accent};
        color: {t.on_accent};
        border: 1px solid {t.accent};
        border-radius: 9px;
        padding: 8px 18px;
        font-size: 13px;
        font-weight: 700;
        letter-spacing: 0.2px;
    }}
    QPushButton#PrimaryCTA:hover {{
        background-color: {t.accent_hover};
        border-color: {t.accent_hover};
    }}
    QPushButton#PrimaryCTA:pressed {{
        background-color: {t.accent_pressed};
        border-color: {t.accent_pressed};
    }}
    QPushButton#PrimaryCTA:focus {{
        border: 2px solid {t.focus_ring};
    }}

    QPushButton#DangerBtn {{
        background-color: {t.danger_soft_bg};
        color: {t.danger};
        border: 1px solid {t.danger_soft_border};
        border-radius: 8px;
        padding: 7px 14px;
        font-size: 12.5px;
        font-weight: 700;
    }}
    QPushButton#DangerBtn:hover {{
        background-color: {t.danger};
        color: {t.on_danger};
        border-color: {t.danger};
    }}
    QPushButton#DangerBtn:pressed {{
        background-color: {t.danger_pressed};
        color: {t.on_danger};
    }}

    QPushButton#GhostBtn {{
        background-color: transparent;
        color: {t.text_secondary};
        border: 1px solid {t.border_subtle};
        border-radius: 7px;
        padding: 5px 10px;
        font-size: 12px;
        font-weight: 600;
    }}
    QPushButton#GhostBtn:hover {{
        background-color: {t.bg_muted};
        color: {t.text_primary};
        border-color: {t.border_default};
    }}
    QPushButton#GhostBtn:pressed {{
        background-color: {t.bg_card_alt};
    }}

    QPushButton#GhostDangerBtn {{
        background-color: transparent;
        color: {t.danger};
        border: 1px solid {t.danger_soft_border};
        border-radius: 7px;
        padding: 5px 10px;
        font-size: 12px;
        font-weight: 600;
    }}
    QPushButton#GhostDangerBtn:hover {{
        background-color: {t.danger_soft_bg};
        border-color: {t.danger};
    }}

    QPushButton#IconBtn {{
        background-color: {t.bg_card};
        color: {t.text_secondary};
        border: 1px solid {t.border_subtle};
        border-radius: 8px;
        padding: 6px;
        min-width: 32px;
        max-width: 32px;
        min-height: 32px;
        max-height: 32px;
    }}
    QPushButton#IconBtn:hover {{
        background-color: {t.bg_muted};
        border-color: {t.border_strong};
        color: {t.text_primary};
    }}

    /* === FILTER / SEGMENTED PILLS === */
    QPushButton#SegmentBtn {{
        background-color: transparent;
        color: {t.text_muted};
        border: none;
        border-radius: 6px;
        padding: 5px 11px;
        font-size: 12px;
        font-weight: 600;
    }}
    QPushButton#SegmentBtn:hover {{
        color: {t.text_primary};
        background-color: {t.bg_muted};
    }}
    QPushButton#SegmentBtn:checked {{
        background-color: {t.accent_soft_bg};
        color: {t.accent};
        border: 1px solid {t.accent_soft_border};
    }}
    #SegmentGroup {{
        background-color: {t.bg_input};
        border: 1px solid {t.border_subtle};
        border-radius: 8px;
        padding: 2px;
    }}

    /* === LOOP CONTROL CLUSTER === */
    #LoopCluster {{
        background-color: {t.bg_input};
        border: 1px solid {t.border_subtle};
        border-radius: 9px;
    }}

    /* === TABS (Modern Underline Navigation) === */
    QTabWidget::pane {{
        border: none;
        background-color: transparent;
    }}
    QTabBar {{
        background-color: transparent;
        qproperty-drawBase: 0;
    }}
    QTabBar::tab {{
        background-color: transparent;
        color: {t.text_muted};
        border: none;
        border-bottom: 2px solid transparent;
        padding: 8px 10px;
        margin-right: 2px;
        font-size: 12.5px;
        font-weight: 600;
    }}
    QTabBar::tab:hover {{
        color: {t.text_primary};
        background-color: {t.bg_card_alt};
        border-top-left-radius: 6px;
        border-top-right-radius: 6px;
    }}
    QTabBar::tab:selected {{
        color: {t.accent};
        border-bottom: 2px solid {t.accent};
    }}

    /* === INPUTS, COMBOBOX, SPINBOX === */
    QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
        background-color: {t.bg_input};
        color: {t.text_primary};
        border: 1px solid {t.border_default};
        border-radius: 7px;
        padding: 5px 9px;
        min-height: 20px;
        font-size: 12.5px;
        selection-background-color: {t.accent};
        selection-color: {t.on_accent};
    }}
    QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover {{
        background-color: {t.bg_input_hover};
        border-color: {t.border_strong};
    }}
    QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
        border: 1.5px solid {t.focus_ring};
        background-color: {t.bg_input_hover};
    }}
    QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{
        background-color: {t.bg_card_alt};
        color: {t.text_disabled};
        border-color: {t.border_subtle};
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        border: none;
        width: 24px;
    }}
    QComboBox::down-arrow {{
        image: url("{chev_down}");
        width: 13px;
        height: 13px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {t.bg_card};
        color: {t.text_primary};
        border: 1px solid {t.border_strong};
        border-radius: 8px;
        padding: 4px;
        selection-background-color: {t.accent_soft_bg};
        selection-color: {t.text_primary};
        outline: 0;
    }}
    QSpinBox::up-button, QSpinBox::down-button {{
        width: 18px;
        border: none;
        background: transparent;
    }}
    QSpinBox::up-arrow {{
        image: url("{chev_up}");
        width: 11px;
        height: 11px;
    }}
    QSpinBox::down-arrow {{
        image: url("{chev_down}");
        width: 11px;
        height: 11px;
    }}
    QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
        background-color: {t.bg_muted};
        border-radius: 4px;
    }}

    /* === CHECKBOXES & RADIOS === */
    QCheckBox, QRadioButton {{
        color: {t.text_primary};
        spacing: 7px;
        font-size: 12.5px;
    }}
    QCheckBox:disabled, QRadioButton:disabled {{
        color: {t.text_disabled};
    }}
    QCheckBox::indicator {{
        width: 16px;
        height: 16px;
        border-radius: 4px;
        border: 1.5px solid {t.border_strong};
        background-color: {t.bg_input};
    }}
    QCheckBox::indicator:hover {{
        border-color: {t.accent};
    }}
    QCheckBox::indicator:checked {{
        background-color: {check_bg};
        border-color: {check_border};
        image: url("{check_svg}");
    }}
    QRadioButton::indicator {{
        width: 15px;
        height: 15px;
        border-radius: 8px;
        border: 1.5px solid {t.border_strong};
        background-color: {t.bg_input};
    }}
    QRadioButton::indicator:checked {{
        background-color: {t.accent};
        border: 3px solid {t.bg_input};
        outline: 1.5px solid {t.accent};
    }}

    /* === STEP NUMBER BADGES === */
    #StepNum {{
        background-color: {t.bg_muted};
        color: {t.accent};
        border: 1px solid {t.border_default};
        border-radius: 6px;
        font-family: "{mono_font}", Consolas, monospace;
        font-size: 10.5px;
        font-weight: 700;
        min-width: 22px;
        max-width: 22px;
        min-height: 20px;
        max-height: 20px;
    }}
    #FormLabel {{
        color: {t.text_secondary};
        font-size: 12px;
        font-weight: 500;
    }}

    /* === LIVE STATUS TABLE === */
    QTableWidget {{
        background-color: {t.bg_card};
        alternate-background-color: {t.bg_card_alt};
        color: {t.text_primary};
        border: 1px solid {t.border_subtle};
        border-radius: 8px;
        gridline-color: transparent;
        selection-background-color: {t.info_soft_bg};
        selection-color: {t.text_primary};
        outline: 0;
        font-size: 12.5px;
    }}
    QTableWidget::item {{
        padding: 5px 8px;
        border-bottom: 1px solid {t.border_subtle};
    }}
    QTableWidget::item:selected {{
        background-color: {t.info_soft_bg};
        color: {t.text_primary};
    }}
    QHeaderView::section {{
        background-color: {t.bg_card_alt};
        color: {t.text_muted};
        border: none;
        border-bottom: 1px solid {t.border_default};
        padding: 7px 8px;
        font-size: 11px;
        font-weight: 700;
        text-transform: uppercase;
    }}

    /* === LIVE LOG CONSOLE === */
    QPlainTextEdit#LogConsole {{
        background-color: {t.log_bg};
        color: {t.log_text};
        border: 1px solid {t.border_subtle};
        border-radius: 8px;
        padding: 6px 8px;
        font-family: "{mono_font}", Consolas, monospace;
        font-size: 12px;
        selection-background-color: {t.accent};
        selection-color: {t.on_accent};
    }}
    QPlainTextEdit#PostEditor {{
        background-color: {t.bg_input};
        color: {t.text_primary};
        border: 1px solid {t.border_default};
        border-radius: 8px;
        padding: 10px;
        font-size: 13px;
    }}
    QPlainTextEdit#PostEditor:focus {{
        border: 1.5px solid {t.focus_ring};
    }}

    /* === SCROLLBARS (Slim, Clean, Modern) === */
    QScrollArea {{
        border: none;
        background-color: transparent;
    }}
    QScrollArea > QWidget > QWidget {{
        background-color: transparent;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 2px 1px;
    }}
    QScrollBar::handle:vertical {{
        background: {t.scroll_handle};
        border-radius: 4px;
        min-height: 28px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {t.scroll_handle_hover};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: none;
        height: 0px;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 8px;
        margin: 1px 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {t.scroll_handle};
        border-radius: 4px;
        min-width: 28px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: {t.scroll_handle_hover};
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: none;
        width: 0px;
    }}

    /* === SPLITTER HANDLES === */
    QSplitter::handle {{
        background-color: transparent;
    }}
    QSplitter::handle:horizontal {{
        width: 8px;
    }}
    QSplitter::handle:vertical {{
        height: 8px;
    }}
    QSplitter::handle:hover {{
        background-color: {t.border_subtle};
        border-radius: 3px;
    }}

    /* === TOAST BANNER === */
    #ToastBanner {{
        background-color: {t.bg_elevated};
        color: {t.text_primary};
        border: 1px solid {t.accent};
        border-radius: 8px;
        padding: 6px 12px;
        font-size: 12px;
        font-weight: 600;
    }}
    """

"""VBAP Studio Main Window — PyQt6 High-DPI Operations Console for Multi-MuMu Macro."""

from __future__ import annotations

import html
import threading
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QTextCursor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from config import AppConfig
from hupsms_client import HupSMSClient, HupSMSError, OTPService
from macro_runner import EmulatorJobState, MacroOptions, MultiMuMuMacroRunner
from mmor_player import DEFAULT_MMOR_DIR, MmorPlayer, MmorStep, discover_mmor_files, parse_mmor_file
from mumu_controller import (
    MuMuController,
    MuMuError,
    MuMuInstance,
    focus_mumu_window,
    format_phone_for_input,
)
from ui.icons import make_app_icon, make_brand_pixmap, make_icon
from ui.theme import (
    DARK_TOKENS,
    LIGHT_TOKENS,
    ThemeTokens,
    apply_win11_titlebar_theme,
    build_palette,
    build_stylesheet,
    pick_mono_font_family,
    pick_ui_font_family,
)
from ui.widgets import (
    ROLE_PILL_BG,
    ROLE_PILL_BORDER,
    ROLE_PILL_FG,
    EmulatorChip,
    KpiPill,
    PasswordLineEdit,
    PostEditorDialog,
    SegmentedControl,
    StatusPillDelegate,
    classify_phase_style,
    make_step_badge,
)
from vbap_smart_macro import (
    DEFAULT_DATA_POST_FILE,
    DEFAULT_POST_FILE,
    SmartMacroConfig,
    VBAPSmartMacro,
    ensure_vbap_hashtag,
    load_default_post_text,
)

NETWORK_OPTIONS = (
    "Tự động (bỏ trống)",
    "viettel",
    "mobifone",
    "vinaphone",
    "vietnamobile",
    "gmobile",
)
MAX_LOG_ENTRIES = 2000


class UiBridge(QObject):
    """Thread-safe signal hub between background macro/network threads and the Qt UI thread."""

    log_emitted = pyqtSignal(str)
    job_state_updated = pyqtSignal(object)
    balance_updated = pyqtSignal(int)
    mumu_loaded = pyqtSignal(list)
    services_loaded = pyqtSignal(list)
    alert_requested = pyqtSignal(str, str, str)  # level ("info"|"warn"|"error"), title, body


class VBAPStudioWindow(QMainWindow):
    """High-DPI PyQt6 Operations Console for VBAP Multi-MuMu Master Macro."""

    def __init__(
        self,
        cfg: AppConfig,
        *,
        auto_connect: bool = True,
        initial_theme: str = "dark",
    ):
        super().__init__()
        self.cfg = cfg
        self.ui_font = pick_ui_font_family()
        self.mono_font = pick_mono_font_family()
        self.tokens: ThemeTokens = DARK_TOKENS if initial_theme != "light" else LIGHT_TOKENS

        self.setWindowTitle("VBAP Studio — Multi-MuMu Master Macro")
        self.setWindowIcon(make_app_icon())
        self.setMinimumSize(940, 580)

        self.bridge = UiBridge(self)
        self.bridge.log_emitted.connect(self._append_log_line)
        self.bridge.job_state_updated.connect(self._apply_job_state_row)
        self.bridge.balance_updated.connect(self._apply_balance)
        self.bridge.mumu_loaded.connect(self._rebuild_mumu_chips)
        self.bridge.services_loaded.connect(self._on_services_loaded)
        self.bridge.alert_requested.connect(self._show_alert_dialog)

        self.client: HupSMSClient | None = None
        self.mumu = MuMuController(cfg.adb_path, cfg.mumu_manager_path)
        self.runner: MultiMuMuMacroRunner | None = None

        self.all_services: list[OTPService] = []
        self.filtered_services: list[OTPService] = []
        self.mumu_instances: list[MuMuInstance] = []
        self.mumu_chips: dict[str, EmulatorChip] = {}
        self.mmor_files: list[Path] = []
        self.job_states: dict[str, EmulatorJobState] = {}
        self._row_by_name: dict[str, int] = {}
        self._standalone_mmor_stop = threading.Event()
        self._post_text_cache = load_default_post_text()
        self._log_entries: list[tuple[str, str]] = []  # (timestamp, raw_message)
        self._log_filter = "all"  # "all" | "error" | "otp"

        self._build_ui()
        self._fit_window_to_screen(pref_w=1180, pref_h=684)
        self._apply_theme(self.tokens)

        if auto_connect:
            QTimer.singleShot(40, self._init_client_and_load)

    # ------------------------------------------------------------------
    # Window sizing & theme orchestration
    # ------------------------------------------------------------------
    def _fit_window_to_screen(self, pref_w: int = 1180, pref_h: int = 684) -> None:
        screen = QApplication.primaryScreen()
        if not screen:
            self.resize(pref_w, pref_h)
            return
        avail = screen.availableGeometry()
        w = min(pref_w, max(940, avail.width() - 28))
        h = min(pref_h, max(580, avail.height() - 36))
        x = avail.left() + max(0, (avail.width() - w) // 2)
        y = avail.top() + max(0, (avail.height() - h) // 2)
        self.setGeometry(x, y, w, h)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        apply_win11_titlebar_theme(self, self.tokens.is_dark)

    def _toggle_theme(self) -> None:
        next_tokens = LIGHT_TOKENS if self.tokens.is_dark else DARK_TOKENS
        self._apply_theme(next_tokens)
        self._show_toast(
            "Đã chuyển sang giao diện Sáng" if not next_tokens.is_dark else "Đã chuyển sang giao diện Tối (Ops Dark)"
        )

    def _apply_theme(self, tokens: ThemeTokens) -> None:
        self.tokens = tokens
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setPalette(build_palette(tokens))
        qss = build_stylesheet(tokens, self.ui_font, self.mono_font)
        self.setStyleSheet(qss)
        apply_win11_titlebar_theme(self, tokens.is_dark)
        self._refresh_icons()
        self._refresh_table_styles()
        self._rerender_log_console()

    def _refresh_icons(self) -> None:
        t = self.tokens
        self.lbl_brand_mark.setPixmap(make_brand_pixmap(28))
        self.kpi_balance.apply_theme(t)
        self.kpi_service.apply_theme(t)
        self.kpi_fleet.apply_theme(t)

        self.btn_refresh_all.setIcon(make_icon("refresh", t.text_secondary, 15))
        self.btn_theme.setIcon(make_icon("sun" if t.is_dark else "moon", t.text_secondary, 16))
        self.btn_theme.setToolTip("Chuyển giao diện Sáng" if t.is_dark else "Chuyển giao diện Tối")

        self.btn_scan_mumu.setIcon(make_icon("scan", t.text_secondary, 14))
        self.btn_select_all.setIcon(make_icon("check-all", t.text_secondary, 14))

        self.btn_run_macro.setIcon(make_icon("play", t.on_accent, 15))
        self.btn_stop_all.setIcon(make_icon("stop", t.danger, 14))

        # Tabs
        self.tabs.setTabIcon(0, make_icon("bolt", t.accent, 14))
        self.tabs.setTabIcon(1, make_icon("key", t.info, 14))
        self.tabs.setTabIcon(2, make_icon("film", t.text_muted, 14))

        # Smart Macro quick tests & editor
        self.btn_edit_post.setIcon(make_icon("edit", t.text_secondary, 14))
        self.btn_test_form.setIcon(make_icon("form", t.text_secondary, 14))
        self.btn_test_smart.setIcon(make_icon("bolt", t.accent, 14))
        self.btn_test_corn.setIcon(make_icon("gift", t.warning, 14))
        self.btn_test_logout.setIcon(make_icon("logout", t.info, 14))

        # OTP tab
        self.ent_password.apply_theme(t)
        self.btn_test_form_tab2.setIcon(make_icon("form", t.text_secondary, 14))

        # MMOR tab
        self.btn_run_mmor_only.setIcon(make_icon("play", t.accent, 14))

        # Table actions
        self.btn_row_focus.setIcon(make_icon("focus", t.text_secondary, 14))
        self.btn_row_repaste.setIcon(make_icon("phone", t.text_secondary, 14))
        self.btn_row_otp.setIcon(make_icon("key", t.text_secondary, 14))
        self.btn_row_cancel.setIcon(make_icon("x-circle", t.danger, 14))

        # Console header
        self.lbl_log_icon.setPixmap(make_icon("terminal", t.info, 15).pixmap(15, 15))
        self.btn_copy_log.setIcon(make_icon("copy", t.text_secondary, 14))
        self.btn_clear_log.setIcon(make_icon("trash", t.text_secondary, 14))

        for chip in self.mumu_chips.values():
            chip.apply_theme(t)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1. Top Command Header
        root.addWidget(self._build_top_header())

        # Body workspace wrapper
        body = QWidget()
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(12, 10, 12, 10)
        body_lay.setSpacing(10)
        root.addWidget(body, 1)

        # 2. Command Deck (MuMu Fleet + Primary CTA & Loop Controls)
        body_lay.addWidget(self._build_command_deck())

        # 3. Main Split Workspace (Left Config Tabs | Right Telemetry + Console)
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.addWidget(self._build_left_config_panel())
        self.main_splitter.addWidget(self._build_right_monitor_panel())
        self.main_splitter.setStretchFactor(0, 44)
        self.main_splitter.setStretchFactor(1, 56)
        self.main_splitter.setSizes([495, 650])
        body_lay.addWidget(self.main_splitter, 1)

        # Floating non-blocking toast (overlays bottom-right without ever squeezing header pills!)
        self.lbl_toast = QLabel(central)
        self.lbl_toast.setObjectName("ToastBanner")
        self.lbl_toast.setVisible(False)
        self.lbl_toast.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(lambda: self.lbl_toast.setVisible(False))

        self._update_quick_summary()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "lbl_toast") and self.lbl_toast.isVisible():
            self._position_toast()

    def _position_toast(self) -> None:
        self.lbl_toast.adjustSize()
        cw = self.centralWidget()
        if not cw:
            return
        x = max(16, cw.width() - self.lbl_toast.width() - 18)
        y = max(62, cw.height() - self.lbl_toast.height() - 18)
        self.lbl_toast.move(x, y)
        self.lbl_toast.raise_()

    def _build_top_header(self) -> QFrame:
        header = QFrame()
        header.setObjectName("TopHeader")
        header.setFixedHeight(54)

        lay = QHBoxLayout(header)
        lay.setContentsMargins(14, 0, 14, 0)
        lay.setSpacing(10)

        # Brand lockup
        self.lbl_brand_mark = QLabel()
        self.lbl_brand_mark.setFixedSize(28, 28)
        lay.addWidget(self.lbl_brand_mark)

        brand_col = QHBoxLayout()
        brand_col.setSpacing(8)
        lbl_title = QLabel("VBAP Studio")
        lbl_title.setObjectName("BrandTitle")
        brand_col.addWidget(lbl_title)

        lbl_badge = QLabel("Multi-MuMu Ops")
        lbl_badge.setObjectName("BrandBadge")
        lbl_badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        lbl_badge.setFixedHeight(22)
        brand_col.addWidget(lbl_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(brand_col)

        # Separator
        sep = QFrame()
        sep.setObjectName("VDivider")
        sep.setFixedHeight(22)
        lay.addWidget(sep)

        # Telemetry KPI pills (compact fixed height)
        self.kpi_balance = KpiPill("wallet", "Số dư", "...", accent_value=True)
        self.kpi_balance.setFixedHeight(32)
        self.kpi_balance.setToolTip(f"HupSMS API Key: {self.cfg.masked_api_key}\nEndpoint: {self.cfg.base_url}")
        lay.addWidget(self.kpi_balance, 0, Qt.AlignmentFlag.AlignVCenter)

        self.kpi_service = KpiPill("bolt", "Dịch vụ", "đang tải...")
        self.kpi_service.setFixedHeight(32)
        lay.addWidget(self.kpi_service, 0, Qt.AlignmentFlag.AlignVCenter)

        self.kpi_fleet = KpiPill("cpu", "Máy ảo", "0 / 0")
        self.kpi_fleet.setFixedHeight(32)
        lay.addWidget(self.kpi_fleet, 0, Qt.AlignmentFlag.AlignVCenter)

        lay.addStretch(1)

        # Utility controls
        self.btn_refresh_all = QPushButton("Làm mới")
        self.btn_refresh_all.setObjectName("GhostBtn")
        self.btn_refresh_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh_all.setToolTip("Quét lại máy ảo MuMu, tải số dư HupSMS & danh sách file .mmor")
        self.btn_refresh_all.clicked.connect(self._refresh_all)
        lay.addWidget(self.btn_refresh_all)

        self.btn_theme = QPushButton()
        self.btn_theme.setObjectName("IconBtn")
        self.btn_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_theme.setAccessibleName("Chuyển chế độ Sáng hoặc Tối")
        self.btn_theme.clicked.connect(self._toggle_theme)
        lay.addWidget(self.btn_theme)

        return header

    def _build_command_deck(self) -> QFrame:
        deck = QFrame()
        deck.setObjectName("CommandDeck")
        lay = QVBoxLayout(deck)
        lay.setContentsMargins(12, 9, 12, 10)
        lay.setSpacing(8)

        # Row A: MuMu Fleet Selector Strip
        fleet_row = QHBoxLayout()
        fleet_row.setSpacing(8)

        lbl_fleet = QLabel("MÁY ẢO MUMU")
        lbl_fleet.setObjectName("SectionEyebrow")
        lbl_fleet.setFixedWidth(92)
        fleet_row.addWidget(lbl_fleet)

        # Horizontal scroll area for chips so many emulators never overflow window width
        self.fleet_scroll = QScrollArea()
        self.fleet_scroll.setWidgetResizable(True)
        self.fleet_scroll.setFixedHeight(34)
        self.fleet_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.fleet_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.fleet_scroll.setFrameShape(QFrame.Shape.NoFrame)

        self.fleet_chips_host = QWidget()
        self.fleet_chips_lay = QHBoxLayout(self.fleet_chips_host)
        self.fleet_chips_lay.setContentsMargins(0, 1, 0, 1)
        self.fleet_chips_lay.setSpacing(6)
        self.lbl_fleet_empty = QLabel("Đang quét danh sách máy ảo MuMuPlayer...")
        self.lbl_fleet_empty.setObjectName("MutedHint")
        self.fleet_chips_lay.addWidget(self.lbl_fleet_empty)
        self.fleet_chips_lay.addStretch(1)
        self.fleet_scroll.setWidget(self.fleet_chips_host)
        fleet_row.addWidget(self.fleet_scroll, 1)

        self.btn_scan_mumu = QPushButton("Quét MuMu")
        self.btn_scan_mumu.setObjectName("GhostBtn")
        self.btn_scan_mumu.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_scan_mumu.clicked.connect(self._load_mumu_async)
        fleet_row.addWidget(self.btn_scan_mumu)

        self.btn_select_all = QPushButton("Chọn hết")
        self.btn_select_all.setObjectName("GhostBtn")
        self.btn_select_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_select_all.clicked.connect(self._select_all_running_mumu)
        fleet_row.addWidget(self.btn_select_all)

        lay.addLayout(fleet_row)

        div = QFrame()
        div.setObjectName("Divider")
        lay.addWidget(div)

        # Row B: Primary Mission CTA + Loop Controls + Stop + Active Mode Pill
        action_row = QHBoxLayout()
        action_row.setSpacing(10)

        self.btn_run_macro = QPushButton("CHẠY MACRO TRỌN GÓI")
        self.btn_run_macro.setObjectName("PrimaryCTA")
        self.btn_run_macro.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_run_macro.setToolTip("Chạy trọn gói song song trên tất cả máy ảo đang chọn — mỗi máy 1 số OTP riêng")
        self.btn_run_macro.clicked.connect(self._run_macro_batch)
        action_row.addWidget(self.btn_run_macro)

        self.btn_stop_all = QPushButton("Dừng tất cả")
        self.btn_stop_all.setObjectName("DangerBtn")
        self.btn_stop_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop_all.setToolTip("Gửi tín hiệu dừng an toàn tới toàn bộ máy ảo đang chạy")
        self.btn_stop_all.clicked.connect(self._stop_all_macro)
        action_row.addWidget(self.btn_stop_all)

        # Loop control cluster
        loop_cluster = QFrame()
        loop_cluster.setObjectName("LoopCluster")
        lc_lay = QHBoxLayout(loop_cluster)
        lc_lay.setContentsMargins(10, 4, 10, 4)
        lc_lay.setSpacing(8)

        lbl_loops = QLabel("Số vòng:")
        lbl_loops.setObjectName("FormLabel")
        lc_lay.addWidget(lbl_loops)

        self.spn_loops = QSpinBox()
        self.spn_loops.setRange(1, 999)
        self.spn_loops.setValue(1)
        self.spn_loops.setFixedWidth(56)
        self.spn_loops.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.spn_loops.valueChanged.connect(lambda _v: self._update_quick_summary())
        lc_lay.addWidget(self.spn_loops)

        self.chk_infinite = QCheckBox("Lặp ∞")
        self.chk_infinite.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_infinite.toggled.connect(self._toggle_infinite_loop)
        lc_lay.addWidget(self.chk_infinite)

        vsep = QFrame()
        vsep.setObjectName("VDivider")
        vsep.setFixedHeight(18)
        lc_lay.addWidget(vsep)

        lbl_delay = QLabel("Nghỉ (s):")
        lbl_delay.setObjectName("FormLabel")
        lc_lay.addWidget(lbl_delay)

        self.ent_loop_delay = QLineEdit("1.0")
        self.ent_loop_delay.setFixedWidth(48)
        self.ent_loop_delay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lc_lay.addWidget(self.ent_loop_delay)

        action_row.addWidget(loop_cluster)
        action_row.addStretch(1)

        self.lbl_quick_summary = QLabel("Smart 6 pha • Lặp 1x")
        self.lbl_quick_summary.setObjectName("SummaryBadge")
        action_row.addWidget(self.lbl_quick_summary)

        lay.addLayout(action_row)
        return deck

    def _build_left_config_panel(self) -> QFrame:
        card = QFrame()
        card.setObjectName("PanelCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 6, 10, 10)
        lay.setSpacing(6)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setUsesScrollButtons(False)
        self.tabs.addTab(self._wrap_scroll(self._build_tab_smart_macro()), "Smart Macro (6 pha)")
        self.tabs.addTab(self._wrap_scroll(self._build_tab_otp_form()), "OTP && Form")
        self.tabs.addTab(self._wrap_scroll(self._build_tab_mmor()), "Macro .mmor")
        lay.addWidget(self.tabs, 1)
        return card

    def _wrap_scroll(self, inner: QWidget) -> QScrollArea:
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sc.setWidget(inner)
        return sc

    def _build_tab_smart_macro(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 8, 6, 4)
        lay.setSpacing(8)

        # Post-OTP Mode Selector
        mode_row = QHBoxLayout()
        mode_row.setSpacing(10)
        lbl_mode = QLabel("Sau OTP:")
        lbl_mode.setObjectName("SectionTitle")
        mode_row.addWidget(lbl_mode)

        self.seg_post_mode = SegmentedControl(
            [("smart", "Smart 6 pha"), ("mmor", "File .mmor"), ("none", "Chỉ OTP")],
            default="smart",
        )
        self.seg_post_mode.value_changed.connect(lambda _v: self._update_quick_summary())
        mode_row.addWidget(self.seg_post_mode, 1)
        lay.addLayout(mode_row)

        # 6-Phase Pipeline Card
        pipe = QFrame()
        pipe.setObjectName("SubCard")
        grid = QGridLayout(pipe)
        grid.setContentsMargins(10, 9, 10, 9)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(7)

        # Phase 01: Display name
        grid.addWidget(make_step_badge("01"), 0, 0, Qt.AlignmentFlag.AlignVCenter)
        lbl_p1 = QLabel("Đặt tên & bỏ qua menu hồ sơ (tự lấy từ ô Họ tên ở tab OTP & Form)")
        lbl_p1.setObjectName("MutedHint")
        lbl_p1.setWordWrap(True)
        grid.addWidget(lbl_p1, 0, 1, 1, 3)

        # Phase 02: Avatar
        grid.addWidget(make_step_badge("02"), 1, 0, Qt.AlignmentFlag.AlignVCenter)
        self.chk_smart_avatar = QCheckBox("Đổi ảnh đại diện (AVT)")
        self.chk_smart_avatar.setChecked(True)
        self.chk_smart_avatar.setCursor(Qt.CursorShape.PointingHandCursor)
        grid.addWidget(self.chk_smart_avatar, 1, 1)

        self.chk_smart_rand_avatar = QCheckBox("Random thư viện")
        self.chk_smart_rand_avatar.setChecked(True)
        self.chk_smart_rand_avatar.setCursor(Qt.CursorShape.PointingHandCursor)
        grid.addWidget(self.chk_smart_rand_avatar, 1, 2, 1, 2)

        # Phase 03: Company & Location
        grid.addWidget(make_step_badge("03"), 2, 0, Qt.AlignmentFlag.AlignVCenter)
        comp_box = QHBoxLayout()
        comp_box.setSpacing(6)
        lbl_comp = QLabel("Doanh nghiệp:")
        lbl_comp.setObjectName("FormLabel")
        comp_box.addWidget(lbl_comp)
        self.ent_company = QLineEdit(self.cfg.default_company)
        self.ent_company.setPlaceholderText("Doanh nghiệp")
        comp_box.addWidget(self.ent_company, 1)

        lbl_loc = QLabel("Địa danh:")
        lbl_loc.setObjectName("FormLabel")
        comp_box.addWidget(lbl_loc)
        self.ent_location = QLineEdit(self.cfg.default_location)
        self.ent_location.setPlaceholderText("Tỉnh / Thành")
        self.ent_location.setFixedWidth(104)
        comp_box.addWidget(self.ent_location)
        grid.addLayout(comp_box, 2, 1, 1, 3)

        # Phase 04: Create Post
        grid.addWidget(make_step_badge("04"), 3, 0, Qt.AlignmentFlag.AlignVCenter)
        self.chk_smart_post = QCheckBox("Đăng bài thơ")
        self.chk_smart_post.setChecked(True)
        self.chk_smart_post.setCursor(Qt.CursorShape.PointingHandCursor)
        grid.addWidget(self.chk_smart_post, 3, 1)

        post_row = QHBoxLayout()
        post_row.setSpacing(6)
        lbl_img = QLabel("Ảnh #:")
        lbl_img.setObjectName("FormLabel")
        post_row.addWidget(lbl_img)
        self.ent_post_image = QLineEdit("5")
        self.ent_post_image.setFixedWidth(40)
        self.ent_post_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        post_row.addWidget(self.ent_post_image)

        self.btn_edit_post = QPushButton("Sửa bài đăng")
        self.btn_edit_post.setObjectName("GhostBtn")
        self.btn_edit_post.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_edit_post.clicked.connect(self._open_post_editor)
        post_row.addWidget(self.btn_edit_post)

        self.lbl_post_preview = QLabel(f"{len(self._post_text_cache)} kt")
        self.lbl_post_preview.setObjectName("MutedHint")
        post_row.addWidget(self.lbl_post_preview)
        post_row.addStretch(1)
        grid.addLayout(post_row, 3, 2, 1, 2)

        # Phase 05: Corn Drop
        grid.addWidget(make_step_badge("05"), 4, 0, Qt.AlignmentFlag.AlignVCenter)
        self.chk_smart_corn = QCheckBox("Thả bắp user:")
        self.chk_smart_corn.setChecked(True)
        self.chk_smart_corn.setCursor(Qt.CursorShape.PointingHandCursor)
        grid.addWidget(self.chk_smart_corn, 4, 1)

        corn_row = QHBoxLayout()
        corn_row.setSpacing(6)
        self.ent_target_user = QLineEdit(self.cfg.default_target_user)
        self.ent_target_user.setPlaceholderText("Username nhận bắp")
        corn_row.addWidget(self.ent_target_user, 1)

        lbl_corn = QLabel("SL:")
        lbl_corn.setObjectName("FormLabel")
        corn_row.addWidget(lbl_corn)
        self.cmb_corn_amount = QComboBox()
        self.cmb_corn_amount.addItems(["5", "10", "20", "50", "100"])
        idx = self.cmb_corn_amount.findText(str(self.cfg.default_corn_amount))
        self.cmb_corn_amount.setCurrentIndex(idx if idx >= 0 else 2)
        self.cmb_corn_amount.setFixedWidth(66)
        corn_row.addWidget(self.cmb_corn_amount)
        grid.addLayout(corn_row, 4, 2, 1, 2)

        # Phase 06: Logout -> RegisterScreen
        grid.addWidget(make_step_badge("06"), 5, 0, Qt.AlignmentFlag.AlignVCenter)
        self.chk_smart_logout = QCheckBox("Đăng xuất → Vào làng → Tạo tài khoản (về RegisterScreen)")
        self.chk_smart_logout.setChecked(True)
        self.chk_smart_logout.setCursor(Qt.CursorShape.PointingHandCursor)
        grid.addWidget(self.chk_smart_logout, 5, 1, 1, 3)

        grid.setColumnStretch(1, 0)
        grid.setColumnStretch(2, 1)
        grid.setColumnStretch(3, 1)
        lay.addWidget(pipe)

        # Architecture note
        lbl_note = QLabel("UI Selector (config/selectors.json) + tỷ lệ wm size động — chạy chuẩn kể cả khi thu nhỏ MuMu.")
        lbl_note.setObjectName("AccentHint")
        lbl_note.setWordWrap(True)
        lay.addWidget(lbl_note)

        # 0đ Quick Test Strip
        lbl_test = QLabel("CHẠY THỬ NHANH (0đ — KHÔNG MUA SỐ)")
        lbl_test.setObjectName("SectionEyebrow")
        lay.addWidget(lbl_test)

        test_grid = QGridLayout()
        test_grid.setSpacing(6)

        self.btn_test_form = QPushButton("Điền Form")
        self.btn_test_form.setObjectName("GhostBtn")
        self.btn_test_form.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_test_form.clicked.connect(self._fill_form_only_batch)
        test_grid.addWidget(self.btn_test_form, 0, 0)

        self.btn_test_smart = QPushButton("Smart Macro")
        self.btn_test_smart.setObjectName("GhostBtn")
        self.btn_test_smart.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_test_smart.clicked.connect(self._run_smart_macro_only_batch)
        test_grid.addWidget(self.btn_test_smart, 0, 1)

        self.btn_test_corn = QPushButton("Thả bắp")
        self.btn_test_corn.setObjectName("GhostBtn")
        self.btn_test_corn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_test_corn.clicked.connect(self._run_corn_only_batch)
        test_grid.addWidget(self.btn_test_corn, 1, 0)

        self.btn_test_logout = QPushButton("Đăng xuất → TK")
        self.btn_test_logout.setObjectName("GhostBtn")
        self.btn_test_logout.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_test_logout.clicked.connect(self._run_logout_only_batch)
        test_grid.addWidget(self.btn_test_logout, 1, 1)

        lay.addLayout(test_grid)
        lay.addStretch(1)
        return w

    def _build_tab_otp_form(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 10, 6, 6)
        lay.setSpacing(10)

        # Group 1: Register Form
        grp_form = QFrame()
        grp_form.setObjectName("SubCard")
        fg = QGridLayout(grp_form)
        fg.setContentsMargins(10, 10, 10, 10)
        fg.setHorizontalSpacing(8)
        fg.setVerticalSpacing(8)

        hdr1 = QHBoxLayout()
        lbl1 = QLabel("FORM ĐĂNG KÝ (TRƯỚC KHI MUA SỐ)")
        lbl1.setObjectName("SectionEyebrow")
        hdr1.addWidget(lbl1)
        hdr1.addStretch(1)
        self.chk_auto_fill = QCheckBox("Tự điền form")
        self.chk_auto_fill.setChecked(True)
        self.chk_auto_fill.setCursor(Qt.CursorShape.PointingHandCursor)
        hdr1.addWidget(self.chk_auto_fill)
        fg.addLayout(hdr1, 0, 0, 1, 4)

        lbl_fn = QLabel("Họ tên:")
        lbl_fn.setObjectName("FormLabel")
        fg.addWidget(lbl_fn, 1, 0)
        self.ent_fullname = QLineEdit(self.cfg.default_fullname)
        self.ent_fullname.setPlaceholderText("VD: ngochuong")
        fg.addWidget(self.ent_fullname, 1, 1)

        lbl_dob = QLabel("Ngày sinh:")
        lbl_dob.setObjectName("FormLabel")
        fg.addWidget(lbl_dob, 1, 2)
        self.ent_dob = QLineEdit(self.cfg.default_dob)
        self.ent_dob.setPlaceholderText("dd/mm/yyyy (<2006)")
        self.ent_dob.setToolTip("Ngày sinh cần nhỏ hơn năm 2006 (VD: 13/02/2000)")
        fg.addWidget(self.ent_dob, 1, 3)

        lbl_pw = QLabel("Mật khẩu:")
        lbl_pw.setObjectName("FormLabel")
        fg.addWidget(lbl_pw, 2, 0)
        self.ent_password = PasswordLineEdit(self.cfg.default_password)
        fg.addWidget(self.ent_password, 2, 1, 1, 2)

        self.btn_test_form_tab2 = QPushButton("Điền thử (0đ)")
        self.btn_test_form_tab2.setObjectName("GhostBtn")
        self.btn_test_form_tab2.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_test_form_tab2.clicked.connect(self._fill_form_only_batch)
        fg.addWidget(self.btn_test_form_tab2, 2, 3)

        fg.setColumnStretch(1, 1)
        fg.setColumnStretch(3, 1)
        lay.addWidget(grp_form)

        # Group 2: HupSMS Service
        grp_svc = QFrame()
        grp_svc.setObjectName("SubCard")
        sg = QGridLayout(grp_svc)
        sg.setContentsMargins(10, 10, 10, 10)
        sg.setHorizontalSpacing(8)
        sg.setVerticalSpacing(8)

        lbl2 = QLabel("DỊCH VỤ HUPSMS OTP")
        lbl2.setObjectName("SectionEyebrow")
        sg.addWidget(lbl2, 0, 0, 1, 6)

        lbl_search = QLabel("Lọc DV:")
        lbl_search.setObjectName("FormLabel")
        sg.addWidget(lbl_search, 1, 0)
        self.ent_search = QLineEdit("VBAP")
        self.ent_search.setPlaceholderText("Tìm dịch vụ...")
        self.ent_search.textChanged.connect(lambda _t: self._apply_service_filter())
        sg.addWidget(self.ent_search, 1, 1)

        lbl_net = QLabel("Mạng:")
        lbl_net.setObjectName("FormLabel")
        sg.addWidget(lbl_net, 1, 2)
        self.cmb_network = QComboBox()
        self.cmb_network.addItems(NETWORK_OPTIONS)
        sg.addWidget(self.cmb_network, 1, 3)

        lbl_pfx = QLabel("Đầu số:")
        lbl_pfx.setObjectName("FormLabel")
        sg.addWidget(lbl_pfx, 1, 4)
        self.ent_prefix = QLineEdit()
        self.ent_prefix.setPlaceholderText("09, 03...")
        self.ent_prefix.setFixedWidth(68)
        sg.addWidget(self.ent_prefix, 1, 5)

        lbl_svc = QLabel("Dịch vụ:")
        lbl_svc.setObjectName("FormLabel")
        sg.addWidget(lbl_svc, 2, 0)
        self.cmb_service = QComboBox()
        self.cmb_service.currentIndexChanged.connect(lambda _i: self._update_quick_summary())
        sg.addWidget(self.cmb_service, 2, 1, 1, 5)

        sg.setColumnStretch(1, 1)
        sg.setColumnStretch(3, 1)
        lay.addWidget(grp_svc)

        # Group 3: Phone & OTP Options
        grp_opt = QFrame()
        grp_opt.setObjectName("SubCard")
        og = QVBoxLayout(grp_opt)
        og.setContentsMargins(10, 10, 10, 10)
        og.setSpacing(8)

        lbl3 = QLabel("TÙY CHỌN NHẬP SĐT & OTP")
        lbl3.setObjectName("SectionEyebrow")
        og.addWidget(lbl3)

        chk_grid = QGridLayout()
        chk_grid.setHorizontalSpacing(12)
        chk_grid.setVerticalSpacing(6)

        self.chk_auto_register = QCheckBox("Tự bấm 'Đăng ký'")
        self.chk_auto_register.setChecked(True)
        self.chk_auto_register.setCursor(Qt.CursorShape.PointingHandCursor)
        chk_grid.addWidget(self.chk_auto_register, 0, 0)

        self.chk_auto_paste_otp = QCheckBox("Tự dán OTP (~0.4s)")
        self.chk_auto_paste_otp.setChecked(True)
        self.chk_auto_paste_otp.setCursor(Qt.CursorShape.PointingHandCursor)
        chk_grid.addWidget(self.chk_auto_paste_otp, 0, 1)

        self.chk_auto_confirm_otp = QCheckBox("Tự bấm 'Xác nhận'")
        self.chk_auto_confirm_otp.setChecked(False)
        self.chk_auto_confirm_otp.setCursor(Qt.CursorShape.PointingHandCursor)
        chk_grid.addWidget(self.chk_auto_confirm_otp, 1, 0)

        self.chk_strip_zero = QCheckBox("Bỏ số 0 đầu (+84)")
        self.chk_strip_zero.setChecked(False)
        self.chk_strip_zero.setCursor(Qt.CursorShape.PointingHandCursor)
        chk_grid.addWidget(self.chk_strip_zero, 1, 1)
        og.addLayout(chk_grid)

        pm_row = QHBoxLayout()
        pm_row.setSpacing(8)
        lbl_pm = QLabel("Kiểu dán:")
        lbl_pm.setObjectName("FormLabel")
        pm_row.addWidget(lbl_pm)
        self.seg_paste_mode = SegmentedControl(
            [("auto", "Auto (register-phone)"), ("direct", "Direct (ô đang chọn)")],
            default="auto",
        )
        pm_row.addWidget(self.seg_paste_mode, 1)
        og.addLayout(pm_row)

        lay.addWidget(grp_opt)
        lay.addStretch(1)
        return w

    def _build_tab_mmor(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 10, 6, 6)
        lay.setSpacing(10)

        card = QFrame()
        card.setObjectName("SubCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 12, 12, 12)
        cl.setSpacing(10)

        lbl_h = QLabel("MUMU OPERATION RECORDER (.MMOR)")
        lbl_h.setObjectName("SectionEyebrow")
        cl.addWidget(lbl_h)

        lbl_desc = QLabel("Chọn file macro quay tay (.mmor) để phát lại trực tiếp trên các máy ảo đã chọn:")
        lbl_desc.setObjectName("MutedHint")
        lbl_desc.setWordWrap(True)
        cl.addWidget(lbl_desc)

        self.cmb_mmor = QComboBox()
        cl.addWidget(self.cmb_mmor)

        spd_row = QHBoxLayout()
        spd_row.setSpacing(8)
        lbl_spd = QLabel("Tốc độ phát:")
        lbl_spd.setObjectName("FormLabel")
        spd_row.addWidget(lbl_spd)

        self.cmb_mmor_speed = QComboBox()
        self.cmb_mmor_speed.addItems(["0.75x", "1.0x", "1.25x", "1.5x", "2.0x"])
        self.cmb_mmor_speed.setCurrentText("1.0x")
        self.cmb_mmor_speed.setFixedWidth(84)
        spd_row.addWidget(self.cmb_mmor_speed)

        self.btn_run_mmor_only = QPushButton("Chạy .mmor ngay")
        self.btn_run_mmor_only.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_run_mmor_only.clicked.connect(self._run_mmor_only_batch)
        spd_row.addWidget(self.btn_run_mmor_only)
        spd_row.addStretch(1)
        cl.addLayout(spd_row)
        lay.addWidget(card)

        tip = QFrame()
        tip.setObjectName("SubCard")
        tl = QVBoxLayout(tip)
        tl.setContentsMargins(12, 10, 12, 10)
        lbl_tip = QLabel(
            "Khuyên dùng tab 'Smart Macro (6 pha)' thay vì .mmor để bắt đúng UI selector, "
            "tự đóng bảng nhiệm vụ và chạy chuẩn ngay cả khi thu nhỏ cửa sổ máy ảo."
        )
        lbl_tip.setObjectName("MutedHint")
        lbl_tip.setWordWrap(True)
        tl.addWidget(lbl_tip)
        lay.addWidget(tip)

        lay.addStretch(1)
        return w

    def _build_right_monitor_panel(self) -> QSplitter:
        right = QSplitter(Qt.Orientation.Vertical)
        right.setChildrenCollapsible(False)

        # --- TOP: Live Emulator Telemetry Table ---
        tbl_card = QFrame()
        tbl_card.setObjectName("PanelCard")
        tl = QVBoxLayout(tbl_card)
        tl.setContentsMargins(12, 10, 12, 10)
        tl.setSpacing(8)

        # Header + contextual row actions
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        lbl_tbl = QLabel("Trạng thái từng máy ảo")
        lbl_tbl.setObjectName("SectionTitle")
        hdr.addWidget(lbl_tbl)

        self.lbl_active_jobs = QLabel("0 dòng")
        self.lbl_active_jobs.setObjectName("SummaryBadge")
        hdr.addWidget(self.lbl_active_jobs)
        hdr.addStretch(1)

        self.btn_row_focus = QPushButton("Focus")
        self.btn_row_focus.setObjectName("GhostBtn")
        self.btn_row_focus.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_row_focus.setToolTip("Đưa cửa sổ máy ảo đang chọn lên trên cùng")
        self.btn_row_focus.clicked.connect(self._focus_selected_row)
        hdr.addWidget(self.btn_row_focus)

        self.btn_row_repaste = QPushButton("Dán SĐT")
        self.btn_row_repaste.setObjectName("GhostBtn")
        self.btn_row_repaste.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_row_repaste.clicked.connect(self._repaste_selected_row)
        hdr.addWidget(self.btn_row_repaste)

        self.btn_row_otp = QPushButton("Dán OTP")
        self.btn_row_otp.setObjectName("GhostBtn")
        self.btn_row_otp.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_row_otp.clicked.connect(self._paste_otp_selected_row)
        hdr.addWidget(self.btn_row_otp)

        self.btn_row_cancel = QPushButton("Hủy / Hoàn tiền")
        self.btn_row_cancel.setObjectName("GhostDangerBtn")
        self.btn_row_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_row_cancel.clicked.connect(self._cancel_selected_row)
        hdr.addWidget(self.btn_row_cancel)
        tl.addLayout(hdr)

        # Stacked Empty State vs Live Table
        self.table_stack = QStackedWidget()

        empty_box = QFrame()
        empty_box.setObjectName("SubCard")
        el = QVBoxLayout(empty_box)
        el.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.setSpacing(6)
        lbl_e1 = QLabel("Chưa có phiên chạy nào")
        lbl_e1.setObjectName("SectionTitle")
        lbl_e1.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_e2 = QLabel("Chọn máy ảo ở thanh trên rồi bấm CHẠY MACRO TRỌN GÓI hoặc nút chạy thử 0đ.")
        lbl_e2.setObjectName("MutedHint")
        lbl_e2.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_e2.setWordWrap(True)
        el.addWidget(lbl_e1)
        el.addWidget(lbl_e2)
        self.table_stack.addWidget(empty_box)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Máy", "Bước hiện tại", "SĐT", "OTP", "Ghi chú"])
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setItemDelegateForColumn(1, StatusPillDelegate(self.table))
        self.table.cellDoubleClicked.connect(self._on_table_cell_double_click)

        hh = self.table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(1, 185)
        self.table_stack.addWidget(self.table)
        self.table_stack.setCurrentIndex(0)

        tl.addWidget(self.table_stack, 1)
        right.addWidget(tbl_card)

        # --- BOTTOM: Live Color-Coded Console ---
        log_card = QFrame()
        log_card.setObjectName("PanelCard")
        ll = QVBoxLayout(log_card)
        ll.setContentsMargins(12, 9, 12, 10)
        ll.setSpacing(6)

        lhdr = QHBoxLayout()
        lhdr.setSpacing(7)
        self.lbl_log_icon = QLabel()
        self.lbl_log_icon.setFixedSize(16, 16)
        lhdr.addWidget(self.lbl_log_icon)

        lbl_log = QLabel("Nhật ký Macro")
        lbl_log.setObjectName("SectionTitle")
        lhdr.addWidget(lbl_log)

        self.lbl_log_count = QLabel("0 dòng")
        self.lbl_log_count.setObjectName("MutedHint")
        lhdr.addWidget(self.lbl_log_count)

        lhdr.addStretch(1)

        self.seg_log_filter = SegmentedControl(
            [("all", "Tất cả"), ("otp", "OTP"), ("error", "Lỗi")],
            default="all",
        )
        self.seg_log_filter.value_changed.connect(self._on_log_filter_changed)
        lhdr.addWidget(self.seg_log_filter)

        self.btn_copy_log = QPushButton("Sao chép")
        self.btn_copy_log.setObjectName("GhostBtn")
        self.btn_copy_log.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_log.clicked.connect(self._copy_logs)
        lhdr.addWidget(self.btn_copy_log)

        self.btn_clear_log = QPushButton("Xóa")
        self.btn_clear_log.setObjectName("GhostBtn")
        self.btn_clear_log.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_log.clicked.connect(self._clear_logs)
        lhdr.addWidget(self.btn_clear_log)

        ll.addLayout(lhdr)

        self.txt_log = QPlainTextEdit()
        self.txt_log.setObjectName("LogConsole")
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumBlockCount(MAX_LOG_ENTRIES)
        ll.addWidget(self.txt_log, 1)

        right.addWidget(log_card)
        right.setStretchFactor(0, 52)
        right.setStretchFactor(1, 48)
        right.setSizes([285, 250])
        return right

    # ------------------------------------------------------------------
    # Feedback & Helpers
    # ------------------------------------------------------------------
    def _show_toast(self, message: str, duration_ms: int = 3200) -> None:
        self.lbl_toast.setText(message)
        self.lbl_toast.setVisible(True)
        self._position_toast()
        self._toast_timer.start(duration_ms)

    def _show_alert_dialog(self, level: str, title: str, body: str) -> None:
        if level == "error":
            QMessageBox.critical(self, title, body)
        elif level == "warn":
            QMessageBox.warning(self, title, body)
        else:
            QMessageBox.information(self, title, body)

    def _toggle_infinite_loop(self, checked: bool) -> None:
        self.spn_loops.setEnabled(not checked)
        self._update_quick_summary()

    def _update_quick_summary(self) -> None:
        mode_map = {"smart": "Smart 6 pha", "mmor": "File .mmor", "none": "Chỉ OTP"}
        mode_txt = mode_map.get(self.seg_post_mode.value(), "Smart 6 pha")
        loop_txt = "∞" if self.chk_infinite.isChecked() else f"{self.spn_loops.value()}x"
        svc = self._get_selected_service()
        if svc:
            self.kpi_service.set_value(f"{svc.name} • {svc.price:,}đ")
            self.kpi_service.setToolTip(svc.label)
        else:
            self.kpi_service.set_value("đang tải...")
        self.lbl_quick_summary.setText(f"{mode_txt} • Lặp {loop_txt}")

        checked_count = len(self._get_checked_instances())
        running_count = sum(1 for inst in self.mumu_instances if inst.is_started)
        self.kpi_fleet.set_value(f"{checked_count} / {running_count} chạy")
        self.btn_run_macro.setText(
            f"CHẠY MACRO TRỌN GÓI ({checked_count} máy)" if checked_count > 0 else "CHẠY MACRO TRỌN GÓI"
        )

    # ------------------------------------------------------------------
    # Thread-safe Logging Console with Semantic Highlighting
    # ------------------------------------------------------------------
    def log(self, msg: str) -> None:
        self.bridge.log_emitted.emit(msg)

    def _matches_log_filter(self, msg: str) -> bool:
        if self._log_filter == "all":
            return True
        low = msg.lower()
        if self._log_filter == "error":
            return any(k in low for k in ("lỗi", "error", "thất bại", "cảnh báo", "không hủy", "anr"))
        if self._log_filter == "otp":
            return any(k in low for k in ("otp", "mua số", "sđt", "hủy đơn", "hoàn", "số dư"))
        return True

    def _format_log_html(self, ts: str, msg: str) -> str:
        t = self.tokens
        low = msg.lower()
        if "[block_logout]" in low or any(k in low for k in ("lỗi", "error", "thất bại")):
            color = t.log_error
        elif "cảnh báo" in low or "chờ kho" in low or "timeout" in low or "hết số" in low or "redo_missions" in low:
            color = t.log_warn
        elif msg.startswith("===") or "bắt đầu" in low:
            color = t.log_info
        elif "[allow_logout]" in low or any(k in low for k in ("xong", "thành công", "đã mua số", "otp", "hoàn tất", "đã lưu")):
            color = t.log_success
        else:
            color = t.log_text
        esc_msg = html.escape(msg)
        return f'<span style="color:{t.log_ts};">[{ts}]</span> <span style="color:{color};">{esc_msg}</span>'

    def _append_log_line(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self._log_entries.append((ts, msg))
        if len(self._log_entries) > MAX_LOG_ENTRIES:
            self._log_entries = self._log_entries[-MAX_LOG_ENTRIES:]

        self.lbl_log_count.setText(f"{len(self._log_entries)} dòng")
        if not self._matches_log_filter(msg):
            return

        sb = self.txt_log.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4
        self.txt_log.appendHtml(self._format_log_html(ts, msg))
        if at_bottom:
            self.txt_log.moveCursor(QTextCursor.MoveOperation.End)

    def _on_log_filter_changed(self, value: str) -> None:
        self._log_filter = value
        self._rerender_log_console()

    def _rerender_log_console(self) -> None:
        self.txt_log.clear()
        matched = [(ts, m) for ts, m in self._log_entries if self._matches_log_filter(m)]
        for ts, m in matched[-400:]:
            self.txt_log.appendHtml(self._format_log_html(ts, m))
        self.txt_log.moveCursor(QTextCursor.MoveOperation.End)
        total = len(self._log_entries)
        shown = len(matched)
        self.lbl_log_count.setText(f"{total} dòng" if self._log_filter == "all" else f"{shown}/{total} dòng")

    def _copy_logs(self) -> None:
        lines = [f"[{ts}] {m}" for ts, m in self._log_entries if self._matches_log_filter(m)]
        if not lines:
            return
        cb = QApplication.clipboard()
        if cb:
            cb.setText("\n".join(lines))
        self._show_toast(f"Đã sao chép {len(lines)} dòng nhật ký")

    def _clear_logs(self) -> None:
        self._log_entries.clear()
        self.txt_log.clear()
        self.lbl_log_count.setText("0 dòng")

    # ------------------------------------------------------------------
    # Client / MuMu / HupSMS / MMOR Loading
    # ------------------------------------------------------------------
    def _init_client_and_load(self) -> None:
        try:
            self.client = HupSMSClient(self.cfg.api_key, self.cfg.base_url)
            self.runner = MultiMuMuMacroRunner(
                client=self.client,
                mumu=self.mumu,
                on_state=lambda st: self.bridge.job_state_updated.emit(st),
                on_log=self.log,
                on_balance=lambda b: self.bridge.balance_updated.emit(b),
            )
            self.log("Khởi tạo HupSMSClient & MultiMuMuMacroRunner thành công.")
        except HupSMSError as exc:
            self.log(f"LỖI cấu hình API: {exc}")
            self.bridge.alert_requested.emit("error", "Thiếu API Key", str(exc))
            return
        self._refresh_all()

    def _refresh_all(self) -> None:
        self._load_mumu_async()
        self._load_hupsms_async()
        self._load_mmor_files()

    def _apply_balance(self, balance: int) -> None:
        self.kpi_balance.set_value(f"{balance:,}đ")

    def _load_mmor_files(self) -> None:
        files = discover_mmor_files(DEFAULT_MMOR_DIR)
        self.mmor_files = files
        labels: list[str] = []
        default_idx = 0
        for idx, p in enumerate(files):
            try:
                info, _ = parse_mmor_file(p)
                labels.append(info.label)
            except Exception:
                labels.append(p.name)
            if p.name.lower() == self.cfg.default_mmor_script.lower():
                default_idx = idx
        self.cmb_mmor.clear()
        self.cmb_mmor.addItems(labels)
        if labels:
            self.cmb_mmor.setCurrentIndex(default_idx)
            self.log(f"Đã nạp {len(files)} file macro MuMu (.mmor) từ {DEFAULT_MMOR_DIR.name}.")

    def _get_selected_mmor_path(self) -> Path | None:
        idx = self.cmb_mmor.currentIndex()
        if idx < 0 or idx >= len(self.mmor_files):
            return None
        return self.mmor_files[idx]

    def _get_mmor_speed(self) -> float:
        raw = self.cmb_mmor_speed.currentText().replace("x", "").strip()
        try:
            return float(raw)
        except ValueError:
            return 1.0

    def _load_mumu_async(self) -> None:
        def _worker() -> None:
            try:
                instances = self.mumu.list_instances(only_running=False)
                self.bridge.mumu_loaded.emit(instances)
                running_names = [i.name for i in instances if i.is_started]
                self.log(f"Đã quét MuMu: {len(instances)} máy ảo | Đang chạy: {', '.join(running_names) or 'Không có'}")
            except MuMuError as exc:
                self.log(f"LỖI quét MuMu: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _rebuild_mumu_chips(self, instances: list[MuMuInstance]) -> None:
        self.mumu_instances = instances
        # Clear existing chips immediately (bounded loop prevents ghost overlap without bare while)
        for _ in range(self.fleet_chips_lay.count() + 1):
            if self.fleet_chips_lay.count() <= 0:
                break
            item = self.fleet_chips_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self.mumu_chips.clear()

        if not instances:
            lbl = QLabel("Không tìm thấy máy ảo MuMu nào — hãy mở MuMuPlayer 12 rồi bấm Quét MuMu.")
            lbl.setObjectName("MutedHint")
            self.fleet_chips_lay.addWidget(lbl)
            self.fleet_chips_lay.addStretch(1)
            self._update_quick_summary()
            return

        for inst in instances:
            chip = EmulatorChip(inst.name, inst.adb_port, inst.is_started)
            chip.apply_theme(self.tokens)
            chip.toggled.connect(lambda _chk: self._update_quick_summary())
            self.mumu_chips[inst.name] = chip
            self.fleet_chips_lay.addWidget(chip)

        self.fleet_chips_lay.addStretch(1)
        self._update_quick_summary()

    def _select_all_running_mumu(self) -> None:
        for inst in self.mumu_instances:
            chip = self.mumu_chips.get(inst.name)
            if chip and inst.is_started:
                chip.setChecked(True)
        self._update_quick_summary()

    def _get_checked_instances(self) -> list[MuMuInstance]:
        selected: list[MuMuInstance] = []
        for inst in self.mumu_instances:
            chip = self.mumu_chips.get(inst.name)
            if inst.is_started and chip and chip.isChecked():
                selected.append(inst)
        return selected

    def _load_hupsms_async(self) -> None:
        if not self.client:
            return

        def _worker() -> None:
            assert self.client is not None
            try:
                balance = self.client.get_balance()
                self.bridge.balance_updated.emit(balance)
                self.log(f"Số dư HupSMS hiện tại: {balance:,}đ")
            except HupSMSError as exc:
                self.log(f"LỖI lấy số dư: [{exc.code}] {exc}")

            try:
                services = self.client.get_services()
                self.bridge.services_loaded.emit(services)
                self.log(f"Đã tải {len(services)} dịch vụ OTP từ HupSMS.")
            except HupSMSError as exc:
                self.log(f"LỖI tải danh sách dịch vụ: [{exc.code}] {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_services_loaded(self, services: list[OTPService]) -> None:
        self.all_services = services
        self._apply_service_filter()

    def _apply_service_filter(self) -> None:
        kw = self.ent_search.text().strip().lower()
        if not kw:
            matched = sorted(self.all_services, key=lambda s: (s.price, s.name.lower()))
        else:
            matched = sorted(
                [s for s in self.all_services if kw in s.name.lower() or kw in s.server.lower()],
                key=lambda s: (s.price, s.name.lower()),
            )
        self.filtered_services = matched
        self.cmb_service.blockSignals(True)
        self.cmb_service.clear()
        self.cmb_service.addItems([s.label for s in matched])
        if matched:
            self.cmb_service.setCurrentIndex(0)
        self.cmb_service.blockSignals(False)
        self._update_quick_summary()

    def _get_selected_service(self) -> OTPService | None:
        idx = self.cmb_service.currentIndex()
        if idx < 0 or idx >= len(self.filtered_services):
            return None
        return self.filtered_services[idx]

    # ------------------------------------------------------------------
    # Config Builders & Modal Editor
    # ------------------------------------------------------------------
    def _build_smart_macro_config(self) -> SmartMacroConfig:
        try:
            img_num = max(1, int(self.ent_post_image.text().strip()))
        except ValueError:
            img_num = 5
        try:
            corn_amt = int(self.cmb_corn_amount.currentText().strip())
        except ValueError:
            corn_amt = 20
        return SmartMacroConfig(
            display_name=self.ent_fullname.text().strip(),
            change_avatar=self.chk_smart_avatar.isChecked(),
            randomize_avatar=self.chk_smart_rand_avatar.isChecked(),
            company=self.ent_company.text().strip(),
            location=self.ent_location.text().strip(),
            save_profile=True,
            create_post=self.chk_smart_post.isChecked(),
            post_text=self._post_text_cache.strip(),
            post_image_number=img_num,
            drop_corn=self.chk_smart_corn.isChecked(),
            target_user=self.ent_target_user.text().strip(),
            corn_amount=corn_amt,
            logout_and_recreate=self.chk_smart_logout.isChecked(),
        )

    def _open_post_editor(self) -> None:
        dlg = PostEditorDialog(self._post_text_cache, self.tokens, self)
        apply_win11_titlebar_theme(dlg, self.tokens.is_dark)
        if dlg.exec() and dlg.saved_text is not None:
            normalized = ensure_vbap_hashtag(dlg.saved_text)
            DEFAULT_DATA_POST_FILE.parent.mkdir(parents=True, exist_ok=True)
            DEFAULT_DATA_POST_FILE.write_text(normalized + "\n", encoding="utf-8")
            DEFAULT_POST_FILE.write_text(normalized + "\n", encoding="utf-8")
            self._post_text_cache = normalized
            self.lbl_post_preview.setText(f"{len(normalized)} kt")
            self.log(f"Đã lưu nội dung bài đăng ({len(normalized)} ký tự) vào data/post_content.txt & default_post.txt.")
            self._show_toast("Đã lưu data/post_content.txt")

    # ------------------------------------------------------------------
    # Macro Batch Actions (100% feature parity with original gui.py)
    # ------------------------------------------------------------------
    def _require_checked_instances(self) -> list[MuMuInstance] | None:
        instances = self._get_checked_instances()
        if not instances:
            QMessageBox.warning(
                self,
                "Chưa chọn máy ảo",
                "Hãy mở ít nhất 1 máy ảo MuMu và bấm chọn trên thanh Máy ảo MuMu phía trên.",
            )
            return None
        return instances

    def _run_macro_batch(self) -> None:
        if not self.runner:
            QMessageBox.warning(self, "Chưa sẵn sàng", "HupSMSClient chưa khởi tạo — hãy kiểm tra API Key trong .env.")
            return
        instances = self._require_checked_instances()
        if not instances:
            return
        svc = self._get_selected_service()
        if not svc:
            QMessageBox.warning(self, "Chưa chọn dịch vụ", "Hãy chọn dịch vụ OTP ở tab 'OTP & Form'.")
            return

        net_val = self.cmb_network.currentText()
        mmor_path = self._get_selected_mmor_path()
        post_mode = self.seg_post_mode.value()
        smart_cfg = self._build_smart_macro_config()
        loops = max(1, int(self.spn_loops.value()))
        try:
            loop_delay = max(0.0, float(self.ent_loop_delay.text().strip()))
        except ValueError:
            loop_delay = 1.0
        infinite = self.chk_infinite.isChecked()

        options = MacroOptions(
            service_id=svc.id,
            network=None if net_val == NETWORK_OPTIONS[0] else net_val,
            prefix=self.ent_prefix.text().strip() or None,
            paste_mode=self.seg_paste_mode.value(),
            strip_leading_zero=self.chk_strip_zero.isChecked(),
            auto_fill_form=self.chk_auto_fill.isChecked(),
            fullname=self.ent_fullname.text().strip(),
            dob=self.ent_dob.text().strip(),
            password=self.ent_password.text().strip(),
            auto_click_register=self.chk_auto_register.isChecked(),
            wait_for_otp=True,
            auto_paste_otp=self.chk_auto_paste_otp.isChecked(),
            auto_click_confirm_otp=self.chk_auto_confirm_otp.isChecked(),
            post_otp_mode=post_mode,
            smart_macro=smart_cfg,
            run_mmor_after_otp=(post_mode == "mmor"),
            mmor_path=mmor_path,
            mmor_speed=self._get_mmor_speed(),
            poll_interval=self.cfg.poll_interval_seconds,
            max_wait_seconds=self.cfg.otp_timeout_seconds,
            max_phone_retries=self.cfg.max_phone_retries,
            fallback_service_ids=self.cfg.fallback_service_ids,
            timeout_switch_threshold=self.cfg.timeout_switch_threshold,
            phone_blacklist_path=self.cfg.phone_blacklist_path,
            phone_blacklist_ttl_seconds=self.cfg.phone_blacklist_ttl_seconds,
            otp_log_path=self.cfg.otp_log_path,
            no_number_wait_seconds=self.cfg.no_number_wait_seconds,
            no_number_max_wait_seconds=self.cfg.no_number_max_wait_seconds,
            no_number_max_retries=self.cfg.no_number_max_retries,
            timeout_retry_cooldown_seconds=self.cfg.timeout_retry_cooldown_seconds,
            loops=loops,
            infinite_loop=infinite,
            loop_delay_seconds=loop_delay,
        )

        loop_label = "∞ vòng" if infinite else f"{loops} vòng"
        self.log(
            f"=== BẮT ĐẦU MACRO TRỌN GÓI ({loop_label}/máy, nghỉ {loop_delay:.1f}s) cho {len(instances)} máy: "
            f"{', '.join(i.name for i in instances)} | Dịch vụ: {svc.label} | Sau OTP: {post_mode} ==="
        )
        self.runner.start_batch(instances, options)
        self._show_toast(f"Đang chạy {len(instances)} máy ảo ({loop_label})")

    def _run_logout_only_batch(self) -> None:
        instances = self._require_checked_instances()
        if not instances:
            return
        self._standalone_mmor_stop.clear()
        self.log(f"=== ĐĂNG XUẤT → VÀO LÀNG → TẠO TÀI KHOẢN cho {', '.join(i.name for i in instances)} ===")
        for inst in instances:
            st = EmulatorJobState(instance=inst, phase="Đăng xuất → Tạo TK...")
            self.bridge.job_state_updated.emit(st)

            def _worker(target_inst: MuMuInstance = inst, target_st: EmulatorJobState = st) -> None:
                try:
                    smart = VBAPSmartMacro(self.mumu)
                    res = smart.logout_and_open_register(
                        target_inst,
                        stop_check=self._standalone_mmor_stop.is_set,
                    )
                    target_st.phase = "Sẵn sàng Tạo TK"
                    target_st.note = res
                    target_st.is_done = True
                    self.bridge.job_state_updated.emit(target_st)
                    self.log(f"[{target_inst.name}] {res}")
                except MuMuError as exc:
                    target_st.phase = "LỖI Đăng xuất"
                    target_st.note = str(exc)
                    target_st.is_error = True
                    self.bridge.job_state_updated.emit(target_st)
                    self.log(f"[{target_inst.name}] LỖI Đăng xuất: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

    def _run_corn_only_batch(self) -> None:
        instances = self._require_checked_instances()
        if not instances:
            return
        cfg = self._build_smart_macro_config()
        self._standalone_mmor_stop.clear()
        self.log(
            f"=== THẢ {cfg.corn_amount} BẮP cho '{cfg.target_user}' trên {', '.join(i.name for i in instances)} ==="
        )
        for inst in instances:
            st = EmulatorJobState(instance=inst, phase=f"Thả {cfg.corn_amount} bắp...")
            self.bridge.job_state_updated.emit(st)

            def _worker(target_inst: MuMuInstance = inst, target_st: EmulatorJobState = st) -> None:
                try:
                    smart = VBAPSmartMacro(self.mumu)
                    res = smart.drop_corn_on_user(
                        target_inst,
                        cfg,
                        stop_check=self._standalone_mmor_stop.is_set,
                    )
                    target_st.phase = "XONG Thả bắp"
                    target_st.note = res
                    target_st.is_done = True
                    self.bridge.job_state_updated.emit(target_st)
                    self.log(f"[{target_inst.name}] {res}")
                except MuMuError as exc:
                    target_st.phase = "LỖI Thả bắp"
                    target_st.note = str(exc)
                    target_st.is_error = True
                    self.bridge.job_state_updated.emit(target_st)
                    self.log(f"[{target_inst.name}] LỖI Thả bắp: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

    def _run_smart_macro_only_batch(self) -> None:
        instances = self._require_checked_instances()
        if not instances:
            return
        smart_cfg = self._build_smart_macro_config()
        self._standalone_mmor_stop.clear()
        self.log(
            f"=== CHẠY SMART MACRO (0đ) cho {', '.join(i.name for i in instances)} "
            f"| AVT={smart_cfg.change_avatar} | DN='{smart_cfg.company}' | ĐĐ='{smart_cfg.location}' "
            f"| Đăng bài={smart_cfg.create_post} (ảnh #{smart_cfg.post_image_number}) ==="
        )
        for inst in instances:
            st = EmulatorJobState(instance=inst, phase="Smart Macro: Bắt đầu...")
            self.bridge.job_state_updated.emit(st)

            def _worker(target_inst: MuMuInstance = inst, target_st: EmulatorJobState = st) -> None:
                try:
                    smart = VBAPSmartMacro(self.mumu)

                    def _on_step(phase_text: str) -> None:
                        target_st.phase = phase_text
                        self.bridge.job_state_updated.emit(target_st)
                        self.log(f"[{target_inst.name}] {phase_text}")

                    res = smart.run(
                        target_inst,
                        smart_cfg,
                        stop_check=self._standalone_mmor_stop.is_set,
                        on_step=_on_step,
                    )
                    stopped = self._standalone_mmor_stop.is_set()
                    target_st.phase = "Đã dừng Smart Macro" if stopped else "XONG Smart Macro"
                    target_st.note = res
                    target_st.is_done = not stopped
                    self.bridge.job_state_updated.emit(target_st)
                    self.log(f"[{target_inst.name}] {res}")
                except MuMuError as exc:
                    target_st.phase = "LỖI Smart Macro"
                    target_st.note = str(exc)
                    target_st.is_error = True
                    self.bridge.job_state_updated.emit(target_st)
                    self.log(f"[{target_inst.name}] LỖI Smart Macro: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

    def _run_mmor_only_batch(self) -> None:
        instances = self._require_checked_instances()
        if not instances:
            return
        mmor_path = self._get_selected_mmor_path()
        if not mmor_path:
            QMessageBox.warning(
                self,
                "Chưa có file macro",
                "Không tìm thấy file .mmor nào trong thư mục Operation Recorder của MuMu.",
            )
            return
        speed = self._get_mmor_speed()
        self._standalone_mmor_stop.clear()
        self.log(f"=== CHẠY MACRO [{mmor_path.name}] ({speed}x) cho {', '.join(i.name for i in instances)} ===")
        for inst in instances:
            st = EmulatorJobState(instance=inst, phase=f"Chạy {mmor_path.stem}...")
            self.bridge.job_state_updated.emit(st)

            def _worker(target_inst: MuMuInstance = inst, target_st: EmulatorJobState = st) -> None:
                try:
                    player = MmorPlayer(self.mumu)

                    def _on_prog(idx: int, total: int, _s: MmorStep) -> None:
                        target_st.phase = f"Macro {mmor_path.stem} ({idx}/{total})"
                        self.bridge.job_state_updated.emit(target_st)

                    res = player.play(
                        instance=target_inst,
                        mmor_path=mmor_path,
                        speed=speed,
                        stop_check=self._standalone_mmor_stop.is_set,
                        on_progress=_on_prog,
                    )
                    stopped = self._standalone_mmor_stop.is_set()
                    target_st.phase = "Đã dừng Macro" if stopped else "XONG Macro"
                    target_st.note = res
                    target_st.is_done = not stopped
                    self.bridge.job_state_updated.emit(target_st)
                    self.log(f"[{target_inst.name}] {res}")
                except MuMuError as exc:
                    target_st.phase = "LỖI Macro"
                    target_st.note = str(exc)
                    target_st.is_error = True
                    self.bridge.job_state_updated.emit(target_st)
                    self.log(f"[{target_inst.name}] LỖI Macro: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

    def _fill_form_only_batch(self) -> None:
        instances = self._require_checked_instances()
        if not instances:
            return
        fullname = self.ent_fullname.text().strip()
        dob = self.ent_dob.text().strip()
        password = self.ent_password.text().strip()
        self.log(f"=== ĐIỀN FORM THỬ (0đ) cho {', '.join(i.name for i in instances)} ===")
        for inst in instances:
            st = EmulatorJobState(instance=inst, phase="Đang điền form...")
            self.bridge.job_state_updated.emit(st)

            def _worker(target_inst: MuMuInstance = inst, target_st: EmulatorJobState = st) -> None:
                try:
                    note = self.mumu.fill_register_profile(target_inst, fullname, dob, password)
                    target_st.phase = "Đã điền Form (0đ)"
                    target_st.note = note
                    target_st.is_done = True
                    self.bridge.job_state_updated.emit(target_st)
                    self.log(f"[{target_inst.name}] Điền form xong: {note}")
                except MuMuError as exc:
                    target_st.phase = "LỖI điền form"
                    target_st.note = str(exc)
                    target_st.is_error = True
                    self.bridge.job_state_updated.emit(target_st)
                    self.log(f"[{target_inst.name}] LỖI điền form: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

    def _stop_all_macro(self) -> None:
        self._standalone_mmor_stop.set()
        if self.runner:
            self.runner.stop_all()
        self._show_toast("Đã gửi lệnh dừng tất cả máy ảo")

    # ------------------------------------------------------------------
    # Live Telemetry Table Updates & Per-Row Controls
    # ------------------------------------------------------------------
    def _apply_job_state_row(self, st: EmulatorJobState) -> None:
        name = st.instance.name
        self.job_states[name] = st
        if self.table_stack.currentIndex() == 0:
            self.table_stack.setCurrentIndex(1)

        if name in self._row_by_name:
            row = self._row_by_name[name]
        else:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._row_by_name[name] = row

        self._populate_table_row(row, st)
        self.lbl_active_jobs.setText(f"{len(self._row_by_name)} máy")

    def _populate_table_row(self, row: int, st: EmulatorJobState) -> None:
        mono = QFont(self.mono_font, 9)
        mono_bold = QFont(self.mono_font, 9, QFont.Weight.DemiBold)
        ui_bold = QFont(self.ui_font, 9, QFont.Weight.DemiBold)

        item_vm = QTableWidgetItem(st.instance.name)
        item_vm.setFont(ui_bold)
        item_vm.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

        sym, fg_hex, bg_hex = classify_phase_style(st.phase, st.is_error, st.is_done, self.tokens)
        border_map = {
            self.tokens.accent_soft_bg: self.tokens.accent_soft_border,
            self.tokens.danger_soft_bg: self.tokens.danger_soft_border,
            self.tokens.warning_soft_bg: self.tokens.warning_soft_border,
            self.tokens.info_soft_bg: self.tokens.info_soft_border,
        }
        item_phase = QTableWidgetItem(f"{sym}  {st.phase}")
        item_phase.setFont(ui_bold)
        item_phase.setToolTip(st.phase)
        item_phase.setData(ROLE_PILL_FG, fg_hex)
        item_phase.setData(ROLE_PILL_BG, bg_hex)
        item_phase.setData(ROLE_PILL_BORDER, border_map.get(bg_hex, fg_hex))

        item_phone = QTableWidgetItem(st.phone or "—")
        item_phone.setFont(mono)
        item_phone.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if st.phone:
            item_phone.setToolTip("Nháy đúp để sao chép SĐT")

        item_otp = QTableWidgetItem(st.otp or "—")
        item_otp.setFont(mono_bold)
        item_otp.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if st.otp:
            item_otp.setForeground(QBrush(QColor(self.tokens.accent)))
            item_otp.setToolTip("Nháy đúp để sao chép mã OTP")

        item_note = QTableWidgetItem(st.note or "")
        item_note.setToolTip(st.note or "")

        self.table.setItem(row, 0, item_vm)
        self.table.setItem(row, 1, item_phase)
        self.table.setItem(row, 2, item_phone)
        self.table.setItem(row, 3, item_otp)
        self.table.setItem(row, 4, item_note)

    def _refresh_table_styles(self) -> None:
        for name, row in self._row_by_name.items():
            st = self.job_states.get(name)
            if st is not None:
                self._populate_table_row(row, st)

    def _on_table_cell_double_click(self, row: int, col: int) -> None:
        if col not in (2, 3):
            return
        item = self.table.item(row, col)
        if not item:
            return
        txt = item.text().strip()
        if not txt or txt == "—":
            return
        cb = QApplication.clipboard()
        if cb:
            cb.setText(txt)
        label = "SĐT" if col == 2 else "OTP"
        self._show_toast(f"Đã sao chép {label}: {txt}")

    def _get_selected_row_state(self) -> EmulatorJobState | None:
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Chưa chọn dòng", "Hãy bấm chọn 1 dòng máy ảo trong bảng trạng thái trước.")
            return None
        item = self.table.item(row, 0)
        if not item:
            return None
        return self.job_states.get(item.text())

    def _focus_selected_row(self) -> None:
        st = self._get_selected_row_state()
        if not st:
            return
        ok = focus_mumu_window(st.instance.main_wnd)
        self.log(f"[{st.instance.name}] Focus cửa sổ: {'Thành công' if ok else 'Không focus được'}")

    def _repaste_selected_row(self) -> None:
        st = self._get_selected_row_state()
        if not st or not st.phone:
            return
        phone_text = format_phone_for_input(st.phone, self.chk_strip_zero.isChecked())
        mode = self.seg_paste_mode.value()

        def _worker() -> None:
            try:
                note = self.mumu.paste_text(st.instance, phone_text, mode=mode, field_type="phone", bring_to_front=False)
                self.log(f"[{st.instance.name}] Dán lại SĐT [{phone_text}] — {note}")
            except MuMuError as exc:
                self.log(f"[{st.instance.name}] LỖI dán lại SĐT: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _paste_otp_selected_row(self) -> None:
        st = self._get_selected_row_state()
        if not st or not st.otp:
            QMessageBox.information(self, "Chưa có OTP", "Máy ảo này chưa nhận được mã OTP.")
            return
        mode = self.seg_paste_mode.value()

        def _worker() -> None:
            try:
                note = self.mumu.paste_text(
                    st.instance,
                    st.otp,
                    mode=mode,
                    field_type="otp",
                    clear_first=False,
                    bring_to_front=False,
                )
                self.log(f"[{st.instance.name}] Dán OTP [{st.otp}] — {note}")
            except MuMuError as exc:
                self.log(f"[{st.instance.name}] LỖI dán OTP: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _cancel_selected_row(self) -> None:
        st = self._get_selected_row_state()
        if not st or not st.order_id or not self.client:
            return

        def _worker() -> None:
            assert self.client is not None
            try:
                refund = self.client.cancel_order(st.order_id)
                st.phase = "Đã hủy đơn"
                st.note = f"Hoàn tiền {refund:,}đ"
                st.is_error = True
                self.bridge.job_state_updated.emit(st)
                self.log(f"[{st.instance.name}] ĐÃ HỦY ĐƠN {st.order_id} — Hoàn {refund:,}đ")
                self._load_hupsms_async()
            except HupSMSError as exc:
                self.log(f"[{st.instance.name}] Không hủy được đơn {st.order_id}: [{exc.code}] {exc}")
                self.bridge.alert_requested.emit("warn", "Không hủy được đơn", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    # ------------------------------------------------------------------
    # Graceful Shutdown
    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802
        self._standalone_mmor_stop.set()
        if self.runner:
            self.runner.stop_all()
        try:
            self.mumu.close_all()
        except Exception:
            pass
        super().closeEvent(event)

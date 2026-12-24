"""Tkinter Desktop GUI: Multi-MuMu Parallel Macro (HupSMS OTP -> MuMuPlayer 12)."""

from __future__ import annotations

import threading
import tkinter as tk
from datetime import datetime
from tkinter import messagebox, scrolledtext, ttk

from config import AppConfig, load_config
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
from vbap_smart_macro import (
    DEFAULT_POST_FILE,
    SmartMacroConfig,
    VBAPSmartMacro,
    load_default_post_text,
)

NETWORK_OPTIONS = ("Tự động (bỏ trống)", "viettel", "mobifone", "vinaphone", "vietnamobile", "gmobile")


class VBAPHupSMSApp(tk.Tk):
    def __init__(self, cfg: AppConfig):
        super().__init__()
        self.cfg = cfg
        self.title("VBAP Multi-MuMu Master Macro — HupSMS OTP → MuMuPlayer 12")
        # Fit comfortably inside user's usable work area (e.g. 1232x720) with zero clipping
        self._fit_window_to_screen(pref_w=1140, pref_h=650)
        self.minsize(920, 560)

        self.client: HupSMSClient | None = None
        self.mumu = MuMuController(cfg.adb_path, cfg.mumu_manager_path)
        self.runner: MultiMuMuMacroRunner | None = None

        self.all_services: list[OTPService] = []
        self.filtered_services: list[OTPService] = []
        self.mumu_instances: list[MuMuInstance] = []
        self.mumu_check_vars: dict[str, tk.BooleanVar] = {}
        self.mmor_files = []
        self.job_states: dict[str, EmulatorJobState] = {}
        self._standalone_mmor_stop = threading.Event()
        self._post_text_cache = load_default_post_text(DEFAULT_POST_FILE)

        self._build_ui()
        self._init_client_and_load()

    def _fit_window_to_screen(self, pref_w: int = 1140, pref_h: int = 650) -> None:
        try:
            import ctypes
            import ctypes.wintypes as wt

            rect = wt.RECT()
            ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
            work_w = max(800, rect.right - rect.left)
            work_h = max(560, rect.bottom - rect.top)
            w = min(pref_w, work_w - 24)
            h = min(pref_h, work_h - 40)
            x = rect.left + (work_w - w) // 2
            y = rect.top + max(4, (work_h - h) // 2 - 8)
            self.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            self.geometry("1120x640")

    def _build_ui(self) -> None:
        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("TNotebook.Tab", padding=(10, 4), font=("Segoe UI", 9, "bold"))
        style.configure("Treeview", rowheight=24)

        main = ttk.Frame(self, padding=8)
        main.pack(fill=tk.BOTH, expand=True)

        # === ROW 1: Compact Top Status & MuMu Selector Bar ===
        top_bar = ttk.LabelFrame(main, text="Kết nối HupSMS & Máy ảo MuMu đang mở (mỗi máy nhận 1 số RIÊNG)", padding=(8, 4))
        top_bar.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(top_bar, text=f"Key: {self.cfg.masked_api_key}").pack(side=tk.LEFT, padx=(0, 12))
        self.lbl_balance = ttk.Label(
            top_bar,
            text="Số dư: ...",
            font=("Segoe UI", 9, "bold"),
            foreground="#0b6e4f",
        )
        self.lbl_balance.pack(side=tk.LEFT, padx=(0, 16))

        ttk.Separator(top_bar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=(0, 12), pady=2)

        self.mumu_checks_frame = ttk.Frame(top_bar)
        self.mumu_checks_frame.pack(side=tk.LEFT, fill=tk.X, expand=True)

        ttk.Button(top_bar, text="Làm mới", command=self._refresh_all).pack(side=tk.RIGHT, padx=(4, 0))
        ttk.Button(top_bar, text="Chọn hết", command=self._select_all_running_mumu).pack(side=tk.RIGHT, padx=(4, 0))
        ttk.Button(top_bar, text="Quét MuMu", command=self._load_mumu_async).pack(side=tk.RIGHT)

        # === ROW 2: Prominent Action Bar (ALWAYS visible!) ===
        act_bar = ttk.Frame(main)
        act_bar.pack(fill=tk.X, pady=(0, 6))

        self.btn_run_macro = tk.Button(
            act_bar,
            text="▶  CHẠY MACRO TRỌN GÓI (TẤT CẢ MÁY ĐÃ CHỌN — MỖI MÁY 1 SỐ)",
            bg="#0b6e4f",
            fg="white",
            activebackground="#095c42",
            activeforeground="white",
            font=("Segoe UI", 10, "bold"),
            padx=16,
            pady=6,
            relief=tk.FLAT,
            cursor="hand2",
            command=self._run_macro_batch,
        )
        self.btn_run_macro.pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(act_bar, text="Số vòng:").pack(side=tk.LEFT)
        self.loops_var = tk.StringVar(value="1")
        self.ent_loops = ttk.Spinbox(act_bar, from_=1, to=999, textvariable=self.loops_var, width=4, justify="center")
        self.ent_loops.pack(side=tk.LEFT, padx=(3, 8))

        self.infinite_loop_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            act_bar,
            text="Lặp ∞",
            variable=self.infinite_loop_var,
            command=self._toggle_infinite_loop,
        ).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(act_bar, text="Nghỉ(s):").pack(side=tk.LEFT)
        self.loop_delay_var = tk.StringVar(value="1.0")
        ttk.Entry(act_bar, textvariable=self.loop_delay_var, width=4, justify="center").pack(side=tk.LEFT, padx=(3, 10))

        ttk.Button(act_bar, text="■ Dừng tất cả", command=self._stop_all_macro).pack(side=tk.LEFT, padx=(0, 10))

        # Quick status badge showing active post-OTP mode + service
        self.lbl_quick_summary = ttk.Label(
            act_bar,
            text="Chế độ: Smart Macro 6 pha | Dịch vụ: đang tải...",
            foreground="#334155",
            font=("Segoe UI", 9),
        )
        self.lbl_quick_summary.pack(side=tk.RIGHT)

        # === ROW 3: Clean 2-Column Middle Area (Notebook LEFT | Live Table RIGHT) ===
        mid = ttk.PanedWindow(main, orient=tk.HORIZONTAL)
        mid.pack(fill=tk.BOTH, expand=True, pady=(0, 6))

        # --- LEFT: Tabbed Configuration Panel ---
        nb = ttk.Notebook(mid)
        mid.add(nb, weight=5)

        # Tab 1: Smart Macro 6 pha (default active!)
        tab_smart = ttk.Frame(nb, padding=8)
        nb.add(tab_smart, text="Smart Macro (6 pha)")

        mode_row = ttk.Frame(tab_smart)
        mode_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(mode_row, text="Sau OTP:", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(0, 8))
        self.post_otp_mode_var = tk.StringVar(value="smart")
        ttk.Radiobutton(mode_row, text="Smart Macro (6 pha)", variable=self.post_otp_mode_var, value="smart", command=self._update_quick_summary).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Radiobutton(mode_row, text="File .mmor", variable=self.post_otp_mode_var, value="mmor", command=self._update_quick_summary).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Radiobutton(mode_row, text="Tắt", variable=self.post_otp_mode_var, value="none", command=self._update_quick_summary).pack(side=tk.LEFT)

        ttk.Separator(tab_smart, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, 6))

        grid_s = ttk.Frame(tab_smart)
        grid_s.pack(fill=tk.X)

        # Row 0: Naming + Skip
        ttk.Label(grid_s, text="[1] Đặt tên & bỏ qua menu hồ sơ (tự động từ ô Họ tên)").grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 4))

        # Row 1: Avatar
        self.smart_avatar_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(grid_s, text="[2] Đổi ảnh đại diện (AVT)", variable=self.smart_avatar_var).grid(row=1, column=0, columnspan=2, sticky="w", pady=2)
        self.smart_rand_avatar_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(grid_s, text="Random ảnh trong thư viện", variable=self.smart_rand_avatar_var).grid(row=1, column=2, columnspan=2, sticky="w", pady=2)

        # Row 2: Company & Location
        ttk.Label(grid_s, text="[3] Doanh nghiệp:").grid(row=2, column=0, sticky="w", pady=3)
        self.company_var = tk.StringVar(value=self.cfg.default_company)
        ttk.Entry(grid_s, textvariable=self.company_var, width=20).grid(row=2, column=1, sticky="ew", padx=(4, 10), pady=3)
        ttk.Label(grid_s, text="Địa danh:").grid(row=2, column=2, sticky="w", pady=3)
        self.location_var = tk.StringVar(value=self.cfg.default_location)
        ttk.Entry(grid_s, textvariable=self.location_var, width=14).grid(row=2, column=3, sticky="ew", padx=(4, 0), pady=3)

        # Row 3: Create Post
        self.smart_post_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(grid_s, text="[4] Đăng bài thơ", variable=self.smart_post_var).grid(row=3, column=0, sticky="w", pady=3)
        post_mid = ttk.Frame(grid_s)
        post_mid.grid(row=3, column=1, columnspan=3, sticky="ew", pady=3)
        ttk.Label(post_mid, text="Ảnh số:").pack(side=tk.LEFT)
        self.post_image_var = tk.StringVar(value="5")
        ttk.Entry(post_mid, textvariable=self.post_image_var, width=4, justify="center").pack(side=tk.LEFT, padx=(4, 8))
        ttk.Button(post_mid, text="Xem / Sửa bài đăng", command=self._open_post_editor).pack(side=tk.LEFT)
        self.lbl_post_preview = ttk.Label(post_mid, text=f"({len(self._post_text_cache)} ký tự)", foreground="#475569")
        self.lbl_post_preview.pack(side=tk.LEFT, padx=(6, 0))

        # Row 4: Corn Drop
        self.smart_corn_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(grid_s, text="[5] Thả bắp user:", variable=self.smart_corn_var).grid(row=4, column=0, sticky="w", pady=3)
        self.target_user_var = tk.StringVar(value=self.cfg.default_target_user)
        ttk.Entry(grid_s, textvariable=self.target_user_var, width=16).grid(row=4, column=1, sticky="ew", padx=(4, 10), pady=3)
        ttk.Label(grid_s, text="Số bắp:").grid(row=4, column=2, sticky="w", pady=3)
        self.corn_amount_var = tk.StringVar(value=str(self.cfg.default_corn_amount))
        ttk.Combobox(grid_s, textvariable=self.corn_amount_var, values=("5", "10", "20", "50", "100"), state="readonly", width=6).grid(row=4, column=3, sticky="w", padx=(4, 0), pady=3)

        # Row 5: Logout -> Vào làng -> Tạo TK
        self.smart_logout_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            grid_s,
            text="[6] Đăng xuất → Vào làng → Tạo tài khoản (về RegisterScreen)",
            variable=self.smart_logout_var,
        ).grid(row=5, column=0, columnspan=4, sticky="w", pady=(3, 6))

        grid_s.columnconfigure(1, weight=1)
        grid_s.columnconfigure(3, weight=1)

        ttk.Label(
            tab_smart,
            text="※ Điều khiển qua UI Selector (config/selectors.json) + tỷ lệ wm size động — chạy chuẩn cả khi thu nhỏ cửa sổ",
            foreground="#0b6e4f",
            font=("Segoe UI", 8),
        ).pack(anchor="w", pady=(0, 6))

        # Quick 0đ test buttons neatly aligned in 1 single row
        test_bar = ttk.Frame(tab_smart)
        test_bar.pack(fill=tk.X, pady=(2, 0))
        ttk.Button(test_bar, text="Điền Form (0đ)", command=self._fill_form_only_batch).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(test_bar, text="Smart Macro (0đ)", command=self._run_smart_macro_only_batch).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(test_bar, text="Thả bắp (0đ)", command=self._run_corn_only_batch).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(test_bar, text="Đăng xuất → Tạo TK", command=self._run_logout_only_batch).pack(side=tk.LEFT)

        # Tab 2: OTP Service & Register Form
        tab_otp = ttk.Frame(nb, padding=8)
        nb.add(tab_otp, text="OTP & Form Đăng Ký")

        form_grp = ttk.LabelFrame(tab_otp, text="Form Đăng ký (chạy trước khi mua số)", padding=6)
        form_grp.pack(fill=tk.X, pady=(0, 6))
        self.auto_fill_form_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(form_grp, text="Tự điền form", variable=self.auto_fill_form_var).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 4))
        ttk.Label(form_grp, text="Họ tên:").grid(row=1, column=0, sticky="w")
        self.fullname_var = tk.StringVar(value=self.cfg.default_fullname)
        ttk.Entry(form_grp, textvariable=self.fullname_var, width=16).grid(row=1, column=1, padx=(4, 10), sticky="ew")
        ttk.Label(form_grp, text="Năm sinh (<2006):").grid(row=1, column=2, sticky="w")
        self.dob_var = tk.StringVar(value=self.cfg.default_dob)
        ttk.Entry(form_grp, textvariable=self.dob_var, width=12).grid(row=1, column=3, padx=(4, 0), sticky="ew")
        ttk.Label(form_grp, text="Mật khẩu:").grid(row=2, column=0, sticky="w", pady=(4, 0))
        self.password_var = tk.StringVar(value=self.cfg.default_password)
        ttk.Entry(form_grp, textvariable=self.password_var, width=16).grid(row=2, column=1, padx=(4, 10), pady=(4, 0), sticky="ew")
        ttk.Button(form_grp, text="Điền Form thử (0đ)", command=self._fill_form_only_batch).grid(row=2, column=2, columnspan=2, sticky="e", pady=(4, 0))
        form_grp.columnconfigure(1, weight=1)
        form_grp.columnconfigure(3, weight=1)

        svc_grp = ttk.LabelFrame(tab_otp, text="Dịch vụ HupSMS OTP", padding=6)
        svc_grp.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(svc_grp, text="Lọc DV:").grid(row=0, column=0, sticky="w")
        self.search_var = tk.StringVar(value="VBAP")
        ent_search = ttk.Entry(svc_grp, textvariable=self.search_var, width=12)
        ent_search.grid(row=0, column=1, padx=(4, 8), sticky="w")
        ent_search.bind("<KeyRelease>", lambda _e: self._apply_service_filter())
        ttk.Label(svc_grp, text="Mạng:").grid(row=0, column=2, sticky="w")
        self.network_var = tk.StringVar(value=NETWORK_OPTIONS[0])
        ttk.Combobox(svc_grp, textvariable=self.network_var, values=NETWORK_OPTIONS, state="readonly", width=15).grid(row=0, column=3, padx=(4, 8), sticky="w")
        ttk.Label(svc_grp, text="Đầu số:").grid(row=0, column=4, sticky="w")
        self.prefix_var = tk.StringVar()
        ttk.Entry(svc_grp, textvariable=self.prefix_var, width=9).grid(row=0, column=5, padx=(4, 0), sticky="ew")
        ttk.Label(svc_grp, text="Dịch vụ:").grid(row=1, column=0, sticky="w", pady=(5, 0))
        self.service_var = tk.StringVar()
        self.cmb_service = ttk.Combobox(svc_grp, textvariable=self.service_var, state="readonly")
        self.cmb_service.grid(row=1, column=1, columnspan=5, padx=(4, 0), pady=(5, 0), sticky="ew")
        self.cmb_service.bind("<<ComboboxSelected>>", lambda _e: self._update_quick_summary())
        svc_grp.columnconfigure(5, weight=1)

        opt_grp = ttk.LabelFrame(tab_otp, text="Tùy chọn nhập SĐT & OTP", padding=6)
        opt_grp.pack(fill=tk.X)
        self.auto_register_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opt_grp, text="Tự bấm 'Đăng ký'", variable=self.auto_register_var).grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.auto_paste_otp_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opt_grp, text="Tự dán OTP (~0.4s)", variable=self.auto_paste_otp_var).grid(row=0, column=1, sticky="w", padx=(0, 10))
        self.auto_confirm_otp_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opt_grp, text="Tự bấm 'Xác nhận'", variable=self.auto_confirm_otp_var).grid(row=0, column=2, sticky="w")
        self.paste_mode_var = tk.StringVar(value="auto")
        ttk.Radiobutton(opt_grp, text="Auto (register-phone)", variable=self.paste_mode_var, value="auto").grid(row=1, column=0, sticky="w", pady=(3, 0))
        ttk.Radiobutton(opt_grp, text="Direct (ô đang chọn)", variable=self.paste_mode_var, value="direct").grid(row=1, column=1, sticky="w", pady=(3, 0))
        self.strip_zero_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opt_grp, text="Bỏ số 0 đầu (+84)", variable=self.strip_zero_var).grid(row=1, column=2, sticky="w", pady=(3, 0))

        # Tab 3: Legacy .mmor Macro
        tab_mmor = ttk.Frame(nb, padding=10)
        nb.add(tab_mmor, text="Macro .mmor")
        self.run_mmor_after_otp_var = tk.BooleanVar(value=True)
        ttk.Label(tab_mmor, text="Chọn file quay tay MuMu Operation Recorder (.mmor):").pack(anchor="w", pady=(0, 6))
        self.mmor_var = tk.StringVar()
        self.cmb_mmor = ttk.Combobox(tab_mmor, textvariable=self.mmor_var, state="readonly")
        self.cmb_mmor.pack(fill=tk.X, pady=(0, 8))
        spd_row = ttk.Frame(tab_mmor)
        spd_row.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(spd_row, text="Tốc độ phát:").pack(side=tk.LEFT)
        self.mmor_speed_var = tk.StringVar(value="1.0x")
        ttk.Combobox(spd_row, textvariable=self.mmor_speed_var, values=("0.75x", "1.0x", "1.25x", "1.5x", "2.0x"), state="readonly", width=8).pack(side=tk.LEFT, padx=(6, 12))
        ttk.Button(spd_row, text="Chạy .mmor ngay", command=self._run_mmor_only_batch).pack(side=tk.LEFT)
        ttk.Label(
            tab_mmor,
            text="Khuyên dùng tab 'Smart Macro (6 pha)' để bắt đúng nút & đóng bảng nhiệm vụ chính xác hơn .mmor.",
            foreground="#64748b",
            wraplength=460,
        ).pack(anchor="w")

        # --- RIGHT: Live Multi-Emulator Status Table ---
        tbl_box = ttk.LabelFrame(mid, text="Trạng thái từng máy ảo (chọn dòng để thao tác riêng)", padding=6)
        mid.add(tbl_box, weight=6)

        cols = ("mumu", "phase", "phone", "otp", "note")
        self.tree = ttk.Treeview(tbl_box, columns=cols, show="headings", height=8)
        self.tree.heading("mumu", text="Máy")
        self.tree.heading("phase", text="Bước hiện tại")
        self.tree.heading("phone", text="SĐT")
        self.tree.heading("otp", text="OTP")
        self.tree.heading("note", text="Ghi chú")

        self.tree.column("mumu", width=62, anchor="center")
        self.tree.column("phase", width=165, anchor="w")
        self.tree.column("phone", width=100, anchor="center")
        self.tree.column("otp", width=70, anchor="center")
        self.tree.column("note", width=190, anchor="w")

        tree_scroll = ttk.Scrollbar(tbl_box, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        tree_frame = ttk.Frame(tbl_box)
        tree_frame.pack(fill=tk.BOTH, expand=True)
        self.tree.pack(in_=tree_frame, side=tk.LEFT, fill=tk.BOTH, expand=True)
        tree_scroll.pack(in_=tree_frame, side=tk.RIGHT, fill=tk.Y)

        row_actions = ttk.Frame(tbl_box)
        row_actions.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(row_actions, text="Focus", command=self._focus_selected_row).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row_actions, text="Dán lại SĐT", command=self._repaste_selected_row).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row_actions, text="Dán OTP", command=self._paste_otp_selected_row).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row_actions, text="Hủy đơn / Hoàn tiền", command=self._cancel_selected_row).pack(side=tk.RIGHT)

        # === ROW 4: Always-Visible Compact Live Log ===
        log_box = ttk.LabelFrame(main, text="Nhật ký Macro", padding=(6, 4))
        log_box.pack(fill=tk.BOTH, expand=False)

        self.txt_log = scrolledtext.ScrolledText(log_box, height=7, font=("Consolas", 9), state=tk.DISABLED)
        self.txt_log.pack(fill=tk.BOTH, expand=True)

        self._update_quick_summary()

    def _toggle_infinite_loop(self) -> None:
        if hasattr(self, "ent_loops"):
            state = tk.DISABLED if self.infinite_loop_var.get() else tk.NORMAL
            self.ent_loops.configure(state=state)
        self._update_quick_summary()

    def _update_quick_summary(self) -> None:
        if not hasattr(self, "lbl_quick_summary"):
            return
        mode_map = {
            "smart": "Smart 6 pha",
            "mmor": ".mmor",
            "none": "Chỉ OTP",
        }
        mode_txt = mode_map.get(self.post_otp_mode_var.get(), "Smart")
        loop_txt = "∞" if (hasattr(self, "infinite_loop_var") and self.infinite_loop_var.get()) else (self.loops_var.get().strip() if hasattr(self, "loops_var") else "1")
        svc = self._get_selected_service() if hasattr(self, "cmb_service") else None
        svc_txt = f"{svc.name} ({svc.price:,}đ)" if svc else "đang tải..."
        self.lbl_quick_summary.configure(text=f"{mode_txt} | Lặp: {loop_txt} | {svc_txt}")

    # --- Logging & Initialization ---
    def log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}\n"

        def _append() -> None:
            self.txt_log.configure(state=tk.NORMAL)
            self.txt_log.insert(tk.END, line)
            self.txt_log.see(tk.END)
            self.txt_log.configure(state=tk.DISABLED)

        self.after(0, _append)

    def _init_client_and_load(self) -> None:
        try:
            self.client = HupSMSClient(self.cfg.api_key, self.cfg.base_url)
            self.runner = MultiMuMuMacroRunner(
                client=self.client,
                mumu=self.mumu,
                on_state=self._on_job_state_update,
                on_log=self.log,
                on_balance=lambda b: self.after(0, lambda: self.lbl_balance.configure(text=f"Số dư: {b:,}đ")),
            )
            self.log("Khởi tạo HupSMSClient & MultiMuMuMacroRunner thành công.")
        except HupSMSError as exc:
            self.log(f"LỖI cấu hình API: {exc}")
            messagebox.showerror("Thiếu API Key", str(exc))
            return
        self._refresh_all()

    def _refresh_all(self) -> None:
        self._load_mumu_async()
        self._load_hupsms_async()
        self._load_mmor_files()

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
        self.cmb_mmor["values"] = labels
        if labels:
            self.cmb_mmor.current(default_idx)
            self.log(f"Đã nạp {len(files)} file macro MuMu (.mmor) từ {DEFAULT_MMOR_DIR.name}.")
        else:
            self.mmor_var.set("")

    def _get_selected_mmor_path(self):
        idx = self.cmb_mmor.current()
        if idx < 0 or idx >= len(self.mmor_files):
            return None
        return self.mmor_files[idx]

    def _get_mmor_speed(self) -> float:
        raw = self.mmor_speed_var.get().replace("x", "").strip()
        try:
            return float(raw)
        except ValueError:
            return 1.0

    def _load_mumu_async(self) -> None:
        def _worker() -> None:
            try:
                instances = self.mumu.list_instances(only_running=False)
                self.mumu_instances = instances
                self.after(0, self._rebuild_mumu_checkboxes)
                running_names = [i.name for i in instances if i.is_started]
                self.log(f"Đã quét MuMu: {len(instances)} máy ảo | Đang chạy: {', '.join(running_names) or 'Không có'}")
            except MuMuError as exc:
                self.log(f"LỖI quét MuMu: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _rebuild_mumu_checkboxes(self) -> None:
        for w in self.mumu_checks_frame.winfo_children():
            w.destroy()
        self.mumu_check_vars.clear()

        for inst in self.mumu_instances:
            var = tk.BooleanVar(value=inst.is_started)
            self.mumu_check_vars[inst.name] = var
            text = f"{inst.name} ({inst.adb_port})" if inst.is_started else f"{inst.name} (Đã tắt)"
            chk = ttk.Checkbutton(
                self.mumu_checks_frame,
                text=text,
                variable=var,
                state=tk.NORMAL if inst.is_started else tk.DISABLED,
            )
            chk.pack(side=tk.LEFT, padx=(0, 14))

    def _select_all_running_mumu(self) -> None:
        for inst in self.mumu_instances:
            if inst.name in self.mumu_check_vars:
                self.mumu_check_vars[inst.name].set(inst.is_started)

    def _get_checked_instances(self) -> list[MuMuInstance]:
        selected: list[MuMuInstance] = []
        for inst in self.mumu_instances:
            var = self.mumu_check_vars.get(inst.name)
            if inst.is_started and var and var.get():
                selected.append(inst)
        return selected

    def _load_hupsms_async(self) -> None:
        if not self.client:
            return

        def _worker() -> None:
            assert self.client is not None
            try:
                balance = self.client.get_balance()
                self.after(0, lambda: self.lbl_balance.configure(text=f"Số dư: {balance:,}đ"))
                self.log(f"Số dư HupSMS hiện tại: {balance:,}đ")
            except HupSMSError as exc:
                self.log(f"LỖI lấy số dư: [{exc.code}] {exc}")

            try:
                self.all_services = self.client.get_services()
                self.after(0, self._apply_service_filter)
                self.log(f"Đã tải {len(self.all_services)} dịch vụ OTP từ HupSMS.")
            except HupSMSError as exc:
                self.log(f"LỖI tải danh sách dịch vụ: [{exc.code}] {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_service_filter(self) -> None:
        kw = self.search_var.get().strip().lower()
        if not kw:
            matched = sorted(self.all_services, key=lambda s: (s.price, s.name.lower()))
        else:
            matched = sorted(
                [s for s in self.all_services if kw in s.name.lower() or kw in s.server.lower()],
                key=lambda s: (s.price, s.name.lower()),
            )
        self.filtered_services = matched
        labels = [s.label for s in matched]
        self.cmb_service["values"] = labels
        if labels:
            self.cmb_service.current(0)
        else:
            self.service_var.set("")
        self._update_quick_summary()

    def _get_selected_service(self) -> OTPService | None:
        idx = self.cmb_service.current()
        if idx < 0 or idx >= len(self.filtered_services):
            return None
        return self.filtered_services[idx]

    def _build_smart_macro_config(self) -> SmartMacroConfig:
        try:
            img_num = max(1, int(self.post_image_var.get().strip()))
        except ValueError:
            img_num = 5
        try:
            corn_amt = int(self.corn_amount_var.get().strip())
        except ValueError:
            corn_amt = 20
        return SmartMacroConfig(
            display_name=self.fullname_var.get().strip(),
            change_avatar=self.smart_avatar_var.get(),
            randomize_avatar=self.smart_rand_avatar_var.get(),
            company=self.company_var.get().strip(),
            location=self.location_var.get().strip(),
            save_profile=True,
            create_post=self.smart_post_var.get(),
            post_text=self._post_text_cache.strip(),
            post_image_number=img_num,
            drop_corn=self.smart_corn_var.get(),
            target_user=self.target_user_var.get().strip(),
            corn_amount=corn_amt,
            logout_and_recreate=self.smart_logout_var.get(),
        )

    def _run_logout_only_batch(self) -> None:
        instances = self._get_checked_instances()
        if not instances:
            messagebox.showwarning("Chưa chọn máy ảo", "Hãy mở ít nhất 1 máy ảo MuMu và tích chọn ở mục 2.")
            return
        self._standalone_mmor_stop.clear()
        self.log(f"=== ĐĂNG XUẤT → VÀO LÀNG → TẠO TÀI KHOẢN cho {', '.join(i.name for i in instances)} ===")
        for inst in instances:
            st = EmulatorJobState(instance=inst, phase="Đăng xuất → Tạo TK...")
            self._on_job_state_update(st)

            def _worker(target_inst: MuMuInstance = inst, target_st: EmulatorJobState = st) -> None:
                try:
                    smart = VBAPSmartMacro(self.mumu)
                    res = smart.logout_and_open_register(
                        target_inst,
                        stop_check=self._standalone_mmor_stop.is_set,
                    )
                    target_st.phase = "Sẵn sàng Tạo TK"
                    target_st.note = res
                    self._on_job_state_update(target_st)
                    self.log(f"[{target_inst.name}] {res}")
                except MuMuError as exc:
                    target_st.phase = "LỖI Đăng xuất"
                    target_st.note = str(exc)
                    self._on_job_state_update(target_st)
                    self.log(f"[{target_inst.name}] LỖI Đăng xuất: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

    def _run_corn_only_batch(self) -> None:
        instances = self._get_checked_instances()
        if not instances:
            messagebox.showwarning("Chưa chọn máy ảo", "Hãy mở ít nhất 1 máy ảo MuMu và tích chọn ở mục 2.")
            return
        cfg = self._build_smart_macro_config()
        self._standalone_mmor_stop.clear()
        self.log(
            f"=== THẢ {cfg.corn_amount} BẮP cho '{cfg.target_user}' trên {', '.join(i.name for i in instances)} ==="
        )
        for inst in instances:
            st = EmulatorJobState(instance=inst, phase=f"Thả {cfg.corn_amount} bắp...")
            self._on_job_state_update(st)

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
                    self._on_job_state_update(target_st)
                    self.log(f"[{target_inst.name}] {res}")
                except MuMuError as exc:
                    target_st.phase = "LỖI Thả bắp"
                    target_st.note = str(exc)
                    self._on_job_state_update(target_st)
                    self.log(f"[{target_inst.name}] LỖI Thả bắp: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

    def _open_post_editor(self) -> None:
        win = tk.Toplevel(self)
        win.title("Nội dung bài đăng VBAP (default_post.txt)")
        win.geometry("560x420")
        win.transient(self)
        win.grab_set()

        txt = scrolledtext.ScrolledText(win, font=("Segoe UI", 10), wrap=tk.WORD)
        txt.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 6))
        txt.insert("1.0", self._post_text_cache)

        bar = ttk.Frame(win, padding=(10, 0, 10, 10))
        bar.pack(fill=tk.X)

        def _save() -> None:
            content = txt.get("1.0", tk.END).strip()
            DEFAULT_POST_FILE.write_text(content + "\n", encoding="utf-8")
            self._post_text_cache = content
            self.lbl_post_preview.configure(text=f"({len(content)} ký tự — default_post.txt)")
            self.log(f"Đã lưu nội dung bài đăng ({len(content)} ký tự) vào default_post.txt.")
            win.destroy()

        ttk.Button(bar, text="Lưu nội dung", command=_save).pack(side=tk.RIGHT)
        ttk.Button(bar, text="Đóng", command=win.destroy).pack(side=tk.RIGHT, padx=(0, 8))

    # --- Multi-Emulator Macro Actions ---
    def _run_macro_batch(self) -> None:
        if not self.runner:
            return
        instances = self._get_checked_instances()
        if not instances:
            messagebox.showwarning("Chưa chọn máy ảo", "Hãy mở ít nhất 1 máy ảo MuMu và tích chọn ở mục 2.")
            return
        svc = self._get_selected_service()
        if not svc:
            messagebox.showwarning("Chưa chọn dịch vụ", "Hãy chọn dịch vụ OTP ở mục 3.")
            return

        net_val = self.network_var.get()
        mmor_path = self._get_selected_mmor_path()
        post_mode = self.post_otp_mode_var.get()
        smart_cfg = self._build_smart_macro_config()
        try:
            loops = max(1, int(self.loops_var.get().strip()))
        except ValueError:
            loops = 1
        try:
            loop_delay = max(0.0, float(self.loop_delay_var.get().strip()))
        except ValueError:
            loop_delay = 1.0
        infinite = self.infinite_loop_var.get()

        options = MacroOptions(
            service_id=svc.id,
            network=None if net_val == NETWORK_OPTIONS[0] else net_val,
            prefix=self.prefix_var.get().strip() or None,
            paste_mode=self.paste_mode_var.get(),
            strip_leading_zero=self.strip_zero_var.get(),
            auto_fill_form=self.auto_fill_form_var.get(),
            fullname=self.fullname_var.get().strip(),
            dob=self.dob_var.get().strip(),
            password=self.password_var.get().strip(),
            auto_click_register=self.auto_register_var.get(),
            wait_for_otp=True,
            auto_paste_otp=self.auto_paste_otp_var.get(),
            auto_click_confirm_otp=self.auto_confirm_otp_var.get(),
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
            otp_resend_after_seconds=self.cfg.otp_resend_after_seconds,
            otp_max_resends=self.cfg.otp_max_resends,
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

    def _run_smart_macro_only_batch(self) -> None:
        instances = self._get_checked_instances()
        if not instances:
            messagebox.showwarning("Chưa chọn máy ảo", "Hãy mở ít nhất 1 máy ảo MuMu và tích chọn ở mục 2.")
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
            self._on_job_state_update(st)

            def _worker(target_inst: MuMuInstance = inst, target_st: EmulatorJobState = st) -> None:
                try:
                    smart = VBAPSmartMacro(self.mumu)

                    def _on_step(phase_text: str) -> None:
                        target_st.phase = phase_text
                        self._on_job_state_update(target_st)
                        self.log(f"[{target_inst.name}] {phase_text}")

                    res = smart.run(
                        target_inst,
                        smart_cfg,
                        stop_check=self._standalone_mmor_stop.is_set,
                        on_step=_on_step,
                    )
                    target_st.phase = "XONG Smart Macro" if not self._standalone_mmor_stop.is_set() else "Đã dừng Smart Macro"
                    target_st.note = res
                    self._on_job_state_update(target_st)
                    self.log(f"[{target_inst.name}] {res}")
                except MuMuError as exc:
                    target_st.phase = "LỖI Smart Macro"
                    target_st.note = str(exc)
                    self._on_job_state_update(target_st)
                    self.log(f"[{target_inst.name}] LỖI Smart Macro: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

    def _run_mmor_only_batch(self) -> None:
        instances = self._get_checked_instances()
        if not instances:
            messagebox.showwarning("Chưa chọn máy ảo", "Hãy mở ít nhất 1 máy ảo MuMu và tích chọn ở mục 2.")
            return
        mmor_path = self._get_selected_mmor_path()
        if not mmor_path:
            messagebox.showwarning("Chưa có file macro", "Không tìm thấy file .mmor nào trong thư mục Operation Recorder của MuMu.")
            return
        speed = self._get_mmor_speed()
        self._standalone_mmor_stop.clear()
        self.log(f"=== CHẠY MACRO [{mmor_path.name}] ({speed}x) cho {', '.join(i.name for i in instances)} ===")

        for inst in instances:
            st = EmulatorJobState(instance=inst, phase=f"Chạy {mmor_path.stem}...")
            self._on_job_state_update(st)

            def _worker(target_inst: MuMuInstance = inst, target_st: EmulatorJobState = st) -> None:
                try:
                    player = MmorPlayer(self.mumu)

                    def _on_prog(idx: int, total: int, _s: MmorStep) -> None:
                        target_st.phase = f"Macro {mmor_path.stem} ({idx}/{total})"
                        self._on_job_state_update(target_st)

                    res = player.play(
                        instance=target_inst,
                        mmor_path=mmor_path,
                        speed=speed,
                        stop_check=self._standalone_mmor_stop.is_set,
                        on_progress=_on_prog,
                    )
                    target_st.phase = "XONG Macro" if not self._standalone_mmor_stop.is_set() else "Đã dừng Macro"
                    target_st.note = res
                    self._on_job_state_update(target_st)
                    self.log(f"[{target_inst.name}] {res}")
                except MuMuError as exc:
                    target_st.phase = "LỖI Macro"
                    target_st.note = str(exc)
                    self._on_job_state_update(target_st)
                    self.log(f"[{target_inst.name}] LỖI Macro: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

    def _fill_form_only_batch(self) -> None:
        instances = self._get_checked_instances()
        if not instances:
            messagebox.showwarning("Chưa chọn máy ảo", "Hãy mở ít nhất 1 máy ảo MuMu và tích chọn ở mục 2.")
            return
        fullname = self.fullname_var.get().strip()
        dob = self.dob_var.get().strip()
        password = self.password_var.get().strip()
        self.log(f"=== ĐIỀN FORM THỬ (0đ) cho {', '.join(i.name for i in instances)} ===")

        for inst in instances:
            st = EmulatorJobState(instance=inst, phase="Đang điền form...")
            self._on_job_state_update(st)

            def _worker(target_inst: MuMuInstance = inst, target_st: EmulatorJobState = st) -> None:
                try:
                    note = self.mumu.fill_register_profile(target_inst, fullname, dob, password)
                    target_st.phase = "Đã điền Form (0đ)"
                    target_st.note = note
                    self._on_job_state_update(target_st)
                    self.log(f"[{target_inst.name}] Điền form xong: {note}")
                except MuMuError as exc:
                    target_st.phase = "LỖI điền form"
                    target_st.note = str(exc)
                    self._on_job_state_update(target_st)
                    self.log(f"[{target_inst.name}] LỖI điền form: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

    def _stop_all_macro(self) -> None:
        self._standalone_mmor_stop.set()
        if self.runner:
            self.runner.stop_all()

    def _on_job_state_update(self, st: EmulatorJobState) -> None:
        self.job_states[st.instance.name] = st

        def _update_row() -> None:
            iid = st.instance.name
            values = (st.instance.name, st.phase, st.phone or "—", st.otp or "—", st.note)
            if self.tree.exists(iid):
                self.tree.item(iid, values=values)
            else:
                self.tree.insert("", tk.END, iid=iid, values=values)

        self.after(0, _update_row)

    def _get_selected_row_state(self) -> EmulatorJobState | None:
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("Chưa chọn dòng", "Hãy bấm chọn 1 dòng máy ảo trong bảng trạng thái trước.")
            return None
        return self.job_states.get(sel[0])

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
        phone_text = format_phone_for_input(st.phone, self.strip_zero_var.get())
        mode = self.paste_mode_var.get()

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
            messagebox.showinfo("Chưa có OTP", "Máy ảo này chưa nhận được mã OTP.")
            return
        mode = self.paste_mode_var.get()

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
                self._on_job_state_update(st)
                self.log(f"[{st.instance.name}] ĐÃ HỦY ĐƠN {st.order_id} — Hoàn {refund:,}đ")
                self._load_hupsms_async()
            except HupSMSError as exc:
                self.log(f"[{st.instance.name}] Không hủy được đơn {st.order_id}: [{exc.code}] {exc}")
                self.after(0, lambda: messagebox.showwarning("Không hủy được đơn", str(exc)))

        threading.Thread(target=_worker, daemon=True).start()


def main() -> None:
    cfg = load_config()
    app = VBAPHupSMSApp(cfg)
    app.mainloop()


if __name__ == "__main__":
    main()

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
        self.geometry("960x880")
        self.minsize(860, 760)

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

        self._build_ui()
        self._init_client_and_load()

    def _build_ui(self) -> None:
        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")

        main = ttk.Frame(self, padding=12)
        main.pack(fill=tk.BOTH, expand=True)

        # --- 1. HupSMS Header ---
        hdr = ttk.LabelFrame(main, text="1. Kết nối HupSMS API", padding=8)
        hdr.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(hdr, text=f"API Key (.env): {self.cfg.masked_api_key}").grid(row=0, column=0, sticky="w")
        self.lbl_balance = ttk.Label(
            hdr,
            text="Số dư: đang tải...",
            font=("Segoe UI", 10, "bold"),
            foreground="#0b6e4f",
        )
        self.lbl_balance.grid(row=0, column=1, padx=20, sticky="w")
        ttk.Button(hdr, text="Làm mới dữ liệu", command=self._refresh_all).grid(row=0, column=2, sticky="e")
        hdr.columnconfigure(1, weight=1)

        # --- 2. Multi-MuMu Selector ---
        mumu_box = ttk.LabelFrame(main, text="2. Chọn các máy ảo MuMu đang mở (mỗi máy sẽ nhận 1 số RIÊNG)", padding=8)
        mumu_box.pack(fill=tk.X, pady=(0, 8))

        top_mumu_bar = ttk.Frame(mumu_box)
        top_mumu_bar.pack(fill=tk.X)
        self.mumu_checks_frame = ttk.Frame(top_mumu_bar)
        self.mumu_checks_frame.pack(side=tk.LEFT, fill=tk.X, expand=True)

        ttk.Button(top_mumu_bar, text="Quét lại MuMu", command=self._load_mumu_async).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(top_mumu_bar, text="Chọn tất cả đang chạy", command=self._select_all_running_mumu).pack(side=tk.RIGHT)

        # Macro Options Row 1
        opt_row1 = ttk.Frame(mumu_box)
        opt_row1.pack(fill=tk.X, pady=(8, 2))
        self.auto_register_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            opt_row1,
            text="Tự bấm nút 'Đăng ký' sau khi dán SĐT",
            variable=self.auto_register_var,
        ).pack(side=tk.LEFT, padx=(0, 16))

        self.auto_paste_otp_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            opt_row1,
            text="Tự dán mã OTP khi nhận được",
            variable=self.auto_paste_otp_var,
        ).pack(side=tk.LEFT, padx=(0, 16))

        self.auto_confirm_otp_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            opt_row1,
            text="Tự bấm 'Xác nhận' sau khi dán OTP",
            variable=self.auto_confirm_otp_var,
        ).pack(side=tk.LEFT)

        # Macro Options Row 2
        opt_row2 = ttk.Frame(mumu_box)
        opt_row2.pack(fill=tk.X, pady=(2, 0))
        self.paste_mode_var = tk.StringVar(value="auto")
        ttk.Radiobutton(
            opt_row2,
            text="Tự tìm ô 'Nhập số điện thoại' (register-phone)",
            variable=self.paste_mode_var,
            value="auto",
        ).pack(side=tk.LEFT, padx=(0, 16))
        ttk.Radiobutton(
            opt_row2,
            text="Dán thẳng vào ô đang focus",
            variable=self.paste_mode_var,
            value="direct",
        ).pack(side=tk.LEFT, padx=(0, 16))

        self.strip_zero_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            opt_row2,
            text="Bỏ số 0 đầu (chỉ dùng nếu app có +84)",
            variable=self.strip_zero_var,
        ).pack(side=tk.LEFT)

        # --- 2b. Auto-fill Register Form ---
        form_box = ttk.LabelFrame(main, text="2b. Thông tin tự điền Form Đăng ký (chạy trước khi mua số)", padding=8)
        form_box.pack(fill=tk.X, pady=(0, 8))

        self.auto_fill_form_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(form_box, text="Tự điền form", variable=self.auto_fill_form_var).grid(row=0, column=0, sticky="w", padx=(0, 10))

        ttk.Label(form_box, text="Họ tên:").grid(row=0, column=1, sticky="w")
        self.fullname_var = tk.StringVar(value=self.cfg.default_fullname)
        ttk.Entry(form_box, textvariable=self.fullname_var, width=16).grid(row=0, column=2, padx=(4, 12), sticky="w")

        ttk.Label(form_box, text="Năm sinh (<2006):").grid(row=0, column=3, sticky="w")
        self.dob_var = tk.StringVar(value=self.cfg.default_dob)
        ttk.Entry(form_box, textvariable=self.dob_var, width=12).grid(row=0, column=4, padx=(4, 12), sticky="w")

        ttk.Label(form_box, text="Mật khẩu:").grid(row=0, column=5, sticky="w")
        self.password_var = tk.StringVar(value=self.cfg.default_password)
        ttk.Entry(form_box, textvariable=self.password_var, width=16).grid(row=0, column=6, padx=(4, 12), sticky="w")

        ttk.Button(form_box, text="Điền Form thử (0đ)", command=self._fill_form_only_batch).grid(row=0, column=7, sticky="e")
        form_box.columnconfigure(7, weight=1)

        # --- 2c. Post-OTP Macro (Smart Macro UI-aware OR .mmor) ---
        mmor_box = ttk.LabelFrame(main, text="2c. Tự chạy Macro sau khi xác nhận OTP thành công", padding=8)
        mmor_box.pack(fill=tk.X, pady=(0, 8))

        mode_row = ttk.Frame(mmor_box)
        mode_row.pack(fill=tk.X, pady=(0, 6))
        self.post_otp_mode_var = tk.StringVar(value="smart")
        ttk.Radiobutton(
            mode_row,
            text="Smart Macro VBAP (Bắt đúng nút, không lệch)",
            variable=self.post_otp_mode_var,
            value="smart",
        ).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Radiobutton(
            mode_row,
            text="Macro quay tay (.mmor)",
            variable=self.post_otp_mode_var,
            value="mmor",
        ).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Radiobutton(
            mode_row,
            text="Không chạy",
            variable=self.post_otp_mode_var,
            value="none",
        ).pack(side=tk.LEFT)

        smart_row = ttk.Frame(mmor_box)
        smart_row.pack(fill=tk.X, pady=(0, 6))
        self.smart_avatar_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(smart_row, text="Đổi AVT", variable=self.smart_avatar_var).pack(side=tk.LEFT, padx=(0, 8))
        self.smart_rand_avatar_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(smart_row, text="Random ảnh", variable=self.smart_rand_avatar_var).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(smart_row, text="Doanh nghiệp:").pack(side=tk.LEFT)
        self.company_var = tk.StringVar(value=self.cfg.default_company)
        ttk.Entry(smart_row, textvariable=self.company_var, width=20).pack(side=tk.LEFT, padx=(4, 10))

        ttk.Label(smart_row, text="Địa danh:").pack(side=tk.LEFT)
        self.location_var = tk.StringVar(value=self.cfg.default_location)
        ttk.Entry(smart_row, textvariable=self.location_var, width=14).pack(side=tk.LEFT, padx=(4, 10))

        ttk.Button(
            smart_row,
            text="Chạy Smart Macro ngay (0đ)",
            command=self._run_smart_macro_only_batch,
        ).pack(side=tk.RIGHT)

        post_row = ttk.Frame(mmor_box)
        post_row.pack(fill=tk.X, pady=(0, 6))
        self.smart_post_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(post_row, text="Đăng bài sau khi sửa hồ sơ", variable=self.smart_post_var).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(post_row, text="Ảnh số:").pack(side=tk.LEFT)
        self.post_image_var = tk.StringVar(value="5")
        ttk.Entry(post_row, textvariable=self.post_image_var, width=5).pack(side=tk.LEFT, padx=(4, 12))

        ttk.Button(post_row, text="Xem / Sửa nội dung bài đăng", command=self._open_post_editor).pack(side=tk.LEFT)
        self._post_text_cache = load_default_post_text(DEFAULT_POST_FILE)
        self.lbl_post_preview = ttk.Label(
            post_row,
            text=f"({len(self._post_text_cache)} ký tự — default_post.txt)",
            foreground="#475569",
        )
        self.lbl_post_preview.pack(side=tk.LEFT, padx=(8, 0))

        corn_row = ttk.Frame(mmor_box)
        corn_row.pack(fill=tk.X, pady=(0, 6))
        self.smart_corn_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(corn_row, text="Thả bắp bài mới nhất của:", variable=self.smart_corn_var).pack(side=tk.LEFT, padx=(0, 6))

        self.target_user_var = tk.StringVar(value=self.cfg.default_target_user)
        ttk.Entry(corn_row, textvariable=self.target_user_var, width=18).pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(corn_row, text="Số bắp:").pack(side=tk.LEFT)
        self.corn_amount_var = tk.StringVar(value=str(self.cfg.default_corn_amount))
        ttk.Combobox(
            corn_row,
            textvariable=self.corn_amount_var,
            values=("5", "10", "20", "50", "100"),
            state="readonly",
            width=6,
        ).pack(side=tk.LEFT, padx=(4, 12))

        ttk.Button(corn_row, text="Thả bắp thử (0đ)", command=self._run_corn_only_batch).pack(side=tk.RIGHT)

        logout_row = ttk.Frame(mmor_box)
        logout_row.pack(fill=tk.X, pady=(0, 6))
        self.smart_logout_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            logout_row,
            text="Xong thì Đăng xuất → Vào làng → Tạo tài khoản",
            variable=self.smart_logout_var,
        ).pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(logout_row, text="Số vòng/máy:").pack(side=tk.LEFT)
        self.loops_var = tk.StringVar(value="1")
        ttk.Entry(logout_row, textvariable=self.loops_var, width=5).pack(side=tk.LEFT, padx=(4, 12))

        ttk.Button(
            logout_row,
            text="Đăng xuất → Tạo TK (0đ)",
            command=self._run_logout_only_batch,
        ).pack(side=tk.RIGHT)

        mmor_row = ttk.Frame(mmor_box)
        mmor_row.pack(fill=tk.X)
        self.run_mmor_after_otp_var = tk.BooleanVar(value=True)
        ttk.Label(mmor_row, text="File .mmor:").pack(side=tk.LEFT)
        self.mmor_var = tk.StringVar()
        self.cmb_mmor = ttk.Combobox(mmor_row, textvariable=self.mmor_var, state="readonly", width=34)
        self.cmb_mmor.pack(side=tk.LEFT, padx=(6, 12), fill=tk.X, expand=True)

        ttk.Label(mmor_row, text="Tốc độ:").pack(side=tk.LEFT)
        self.mmor_speed_var = tk.StringVar(value="1.0x")
        ttk.Combobox(
            mmor_row,
            textvariable=self.mmor_speed_var,
            values=("0.75x", "1.0x", "1.25x", "1.5x", "2.0x"),
            state="readonly",
            width=7,
        ).pack(side=tk.LEFT, padx=(4, 12))

        ttk.Button(mmor_row, text="Chạy .mmor ngay", command=self._run_mmor_only_batch).pack(side=tk.RIGHT)

        # --- 3. Service Picker ---
        svc_box = ttk.LabelFrame(main, text="3. Chọn dịch vụ OTP trên HupSMS", padding=8)
        svc_box.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(svc_box, text="Lọc dịch vụ:").grid(row=0, column=0, sticky="w")
        self.search_var = tk.StringVar(value="VBAP")
        ent_search = ttk.Entry(svc_box, textvariable=self.search_var, width=20)
        ent_search.grid(row=0, column=1, padx=8, sticky="w")
        ent_search.bind("<KeyRelease>", lambda _e: self._apply_service_filter())

        ttk.Label(svc_box, text="Nhà mạng:").grid(row=0, column=2, sticky="w", padx=(10, 4))
        self.network_var = tk.StringVar(value=NETWORK_OPTIONS[0])
        ttk.Combobox(svc_box, textvariable=self.network_var, values=NETWORK_OPTIONS, state="readonly", width=18).grid(row=0, column=3, sticky="w")

        ttk.Label(svc_box, text="Đầu số:").grid(row=0, column=4, sticky="w", padx=(10, 4))
        self.prefix_var = tk.StringVar()
        ttk.Entry(svc_box, textvariable=self.prefix_var, width=16).grid(row=0, column=5, sticky="w")

        ttk.Label(svc_box, text="Dịch vụ:").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.service_var = tk.StringVar()
        self.cmb_service = ttk.Combobox(svc_box, textvariable=self.service_var, state="readonly")
        self.cmb_service.grid(row=1, column=1, columnspan=5, padx=(8, 0), pady=(6, 0), sticky="ew")
        svc_box.columnconfigure(5, weight=1)

        # --- Main Action Buttons ---
        act_frame = ttk.Frame(main)
        act_frame.pack(fill=tk.X, pady=(2, 8))

        self.btn_run_macro = tk.Button(
            act_frame,
            text="CHẠY MACRO TẤT CẢ MÁY ĐÃ CHỌN (MỖI MÁY 1 SỐ)",
            bg="#0b6e4f",
            fg="white",
            font=("Segoe UI", 10, "bold"),
            padx=16,
            pady=8,
            relief=tk.FLAT,
            cursor="hand2",
            command=self._run_macro_batch,
        )
        self.btn_run_macro.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(act_frame, text="Dừng chờ OTP tất cả", command=self._stop_all_macro).pack(side=tk.LEFT, padx=(0, 8))

        # --- 4. Live Multi-Emulator Table ---
        tbl_box = ttk.LabelFrame(main, text="4. Trạng thái Macro từng máy ảo (bấm chọn dòng để thao tác riêng)", padding=8)
        tbl_box.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

        cols = ("mumu", "phase", "order_id", "phone", "otp", "note")
        self.tree = ttk.Treeview(tbl_box, columns=cols, show="headings", height=6)
        self.tree.heading("mumu", text="Máy ảo")
        self.tree.heading("phase", text="Trạng thái")
        self.tree.heading("order_id", text="Mã đơn")
        self.tree.heading("phone", text="Số điện thoại")
        self.tree.heading("otp", text="Mã OTP")
        self.tree.heading("note", text="Ghi chú / Hành động")

        self.tree.column("mumu", width=90, anchor="center")
        self.tree.column("phase", width=155, anchor="w")
        self.tree.column("order_id", width=120, anchor="center")
        self.tree.column("phone", width=115, anchor="center")
        self.tree.column("otp", width=90, anchor="center")
        self.tree.column("note", width=290, anchor="w")
        self.tree.pack(fill=tk.BOTH, expand=True)

        row_actions = ttk.Frame(tbl_box)
        row_actions.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(row_actions, text="Focus cửa sổ máy chọn", command=self._focus_selected_row).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(row_actions, text="Dán lại SĐT (máy chọn)", command=self._repaste_selected_row).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(row_actions, text="Dán OTP (máy chọn)", command=self._paste_otp_selected_row).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(row_actions, text="Hủy đơn / Hoàn tiền (máy chọn)", command=self._cancel_selected_row).pack(side=tk.RIGHT)

        # --- 5. Logs ---
        log_box = ttk.LabelFrame(main, text="5. Nhật ký Macro", padding=6)
        log_box.pack(fill=tk.BOTH, expand=True)

        self.txt_log = scrolledtext.ScrolledText(log_box, height=8, font=("Consolas", 9), state=tk.DISABLED)
        self.txt_log.pack(fill=tk.BOTH, expand=True)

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
            loops=loops,
        )

        self.log(
            f"=== BẮT ĐẦU MACRO TRỌN GÓI ({loops} vòng/máy) cho {len(instances)} máy: "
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
            values = (st.instance.name, st.phase, st.order_id or "—", st.phone or "—", st.otp or "—", st.note)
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
                note = self.mumu.paste_text(st.instance, phone_text, mode=mode, field_type="phone", bring_to_front=True)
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
                    bring_to_front=True,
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

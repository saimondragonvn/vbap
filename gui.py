"""Tkinter Desktop GUI for buying HupSMS OTP numbers and pasting into MuMuPlayer 12."""

from __future__ import annotations

import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import messagebox, scrolledtext, ttk

from config import AppConfig, load_config
from hupsms_client import HupSMSClient, HupSMSError, OTPService, OrderStatus, RentOrder
from mumu_controller import (
    MuMuController,
    MuMuError,
    MuMuInstance,
    copy_to_windows_clipboard,
    focus_mumu_window,
    format_phone_for_input,
)

NETWORK_OPTIONS = ("Tự động (bỏ trống)", "viettel", "mobifone", "vinaphone", "vietnamobile", "gmobile")


class VBAPHupSMSApp(tk.Tk):
    def __init__(self, cfg: AppConfig):
        super().__init__()
        self.cfg = cfg
        self.title("VBAP Tool — HupSMS OTP → MuMuPlayer 12")
        self.geometry("760x720")
        self.minsize(700, 650)

        self.client: HupSMSClient | None = None
        self.mumu = MuMuController(cfg.adb_path, cfg.mumu_manager_path)

        self.all_services: list[OTPService] = []
        self.filtered_services: list[OTPService] = []
        self.mumu_instances: list[MuMuInstance] = []

        self.current_order: RentOrder | None = None
        self.current_otp: str | None = None
        self._stop_poll_event = threading.Event()
        self._poll_thread: threading.Thread | None = None

        self._build_ui()
        self._init_client_and_load()

    def _build_ui(self) -> None:
        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")

        main = ttk.Frame(self, padding=12)
        main.pack(fill=tk.BOTH, expand=True)

        # --- Top Header: API Key & Balance ---
        hdr = ttk.LabelFrame(main, text="1. Kết nối HupSMS API", padding=10)
        hdr.pack(fill=tk.X, pady=(0, 8))

        self.lbl_key = ttk.Label(hdr, text=f"API Key (.env): {self.cfg.masked_api_key}")
        self.lbl_key.grid(row=0, column=0, sticky="w")

        self.lbl_balance = ttk.Label(hdr, text="Số dư: đang tải...", font=("Segoe UI", 10, "bold"), foreground="#0b6e4f")
        self.lbl_balance.grid(row=0, column=1, padx=20, sticky="w")

        self.btn_refresh_all = ttk.Button(hdr, text="Làm mới dữ liệu", command=self._refresh_all)
        self.btn_refresh_all.grid(row=0, column=2, sticky="e")
        hdr.columnconfigure(1, weight=1)

        # --- MuMu Section ---
        mumu_box = ttk.LabelFrame(main, text="2. Máy ảo MuMuPlayer 12 đang mở", padding=10)
        mumu_box.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(mumu_box, text="Chọn máy ảo:").grid(row=0, column=0, sticky="w")
        self.mumu_var = tk.StringVar()
        self.cmb_mumu = ttk.Combobox(mumu_box, textvariable=self.mumu_var, state="readonly", width=48)
        self.cmb_mumu.grid(row=0, column=1, padx=8, sticky="ew")

        ttk.Button(mumu_box, text="Quét MuMu", command=self._load_mumu_async).grid(row=0, column=2, padx=(0, 6))
        ttk.Button(mumu_box, text="Chuyển sang MuMu", command=self._focus_selected_mumu).grid(row=0, column=3)
        mumu_box.columnconfigure(1, weight=1)

        # Paste Options
        opt_row = ttk.Frame(mumu_box)
        opt_row.grid(row=1, column=0, columnspan=4, sticky="w", pady=(8, 0))

        self.paste_mode_var = tk.StringVar(value="auto")
        ttk.Radiobutton(opt_row, text="Tự tìm ô SĐT (UIAutomator)", variable=self.paste_mode_var, value="auto").pack(side=tk.LEFT, padx=(0, 14))
        ttk.Radiobutton(opt_row, text="Dán thẳng vào ô đang chọn", variable=self.paste_mode_var, value="direct").pack(side=tk.LEFT, padx=(0, 14))

        self.strip_zero_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opt_row, text="Bỏ số 0 đầu (khi app có +84)", variable=self.strip_zero_var).pack(side=tk.LEFT, padx=(0, 14))

        self.auto_paste_otp_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opt_row, text="Tự dán OTP khi có mã", variable=self.auto_paste_otp_var).pack(side=tk.LEFT)

        # --- Service Section ---
        svc_box = ttk.LabelFrame(main, text="3. Chọn dịch vụ OTP trên HupSMS", padding=10)
        svc_box.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(svc_box, text="Lọc dịch vụ:").grid(row=0, column=0, sticky="w")
        self.search_var = tk.StringVar(value="VBAP")
        self.ent_search = ttk.Entry(svc_box, textvariable=self.search_var, width=22)
        self.ent_search.grid(row=0, column=1, padx=8, sticky="w")
        self.ent_search.bind("<KeyRelease>", lambda _e: self._apply_service_filter())

        ttk.Label(svc_box, text="Nhà mạng:").grid(row=0, column=2, sticky="w", padx=(10, 4))
        self.network_var = tk.StringVar(value=NETWORK_OPTIONS[0])
        ttk.Combobox(svc_box, textvariable=self.network_var, values=NETWORK_OPTIONS, state="readonly", width=18).grid(row=0, column=3, sticky="w")

        ttk.Label(svc_box, text="Đầu số:").grid(row=0, column=4, sticky="w", padx=(10, 4))
        self.prefix_var = tk.StringVar()
        ttk.Entry(svc_box, textvariable=self.prefix_var, width=14).grid(row=0, column=5, sticky="w")

        ttk.Label(svc_box, text="Dịch vụ:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.service_var = tk.StringVar()
        self.cmb_service = ttk.Combobox(svc_box, textvariable=self.service_var, state="readonly")
        self.cmb_service.grid(row=1, column=1, columnspan=5, padx=(8, 0), pady=(8, 0), sticky="ew")
        svc_box.columnconfigure(5, weight=1)

        # --- Action Buttons ---
        act_frame = ttk.Frame(main)
        act_frame.pack(fill=tk.X, pady=(2, 8))

        self.btn_buy_paste = tk.Button(
            act_frame,
            text="MUA SỐ & DÁN VÀO MUMU",
            bg="#0b6e4f",
            fg="white",
            font=("Segoe UI", 10, "bold"),
            padx=16,
            pady=8,
            relief=tk.FLAT,
            cursor="hand2",
            command=self._buy_and_paste_async,
        )
        self.btn_buy_paste.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_repaste_phone = ttk.Button(act_frame, text="Dán lại SĐT", command=self._repaste_phone_async, state=tk.DISABLED)
        self.btn_repaste_phone.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_paste_otp = ttk.Button(act_frame, text="Dán OTP vào MuMu", command=self._paste_otp_async, state=tk.DISABLED)
        self.btn_paste_otp.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_cancel = ttk.Button(act_frame, text="Hủy đơn / Hoàn tiền", command=self._cancel_order_async, state=tk.DISABLED)
        self.btn_cancel.pack(side=tk.RIGHT)

        # --- Active Order Card ---
        order_box = ttk.LabelFrame(main, text="4. Đơn thuê số hiện tại & Mã OTP", padding=10)
        order_box.pack(fill=tk.X, pady=(0, 8))

        self.var_order_id = tk.StringVar(value="—")
        self.var_phone = tk.StringVar(value="—")
        self.var_otp = tk.StringVar(value="Chờ mua số...")
        self.var_sms = tk.StringVar(value="—")

        ttk.Label(order_box, text="Mã đơn:").grid(row=0, column=0, sticky="w")
        ttk.Label(order_box, textvariable=self.var_order_id, font=("Consolas", 10)).grid(row=0, column=1, sticky="w", padx=8)

        ttk.Label(order_box, text="Số điện thoại:").grid(row=0, column=2, sticky="w", padx=(20, 0))
        ttk.Label(order_box, textvariable=self.var_phone, font=("Consolas", 12, "bold"), foreground="#1d4ed8").grid(row=0, column=3, sticky="w", padx=8)

        ttk.Label(order_box, text="Mã OTP:").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Label(order_box, textvariable=self.var_otp, font=("Consolas", 14, "bold"), foreground="#b91c1c").grid(row=1, column=1, columnspan=3, sticky="w", padx=8, pady=(6, 0))

        ttk.Label(order_box, text="Nội dung SMS:").grid(row=2, column=0, sticky="w", pady=(4, 0))
        ttk.Label(order_box, textvariable=self.var_sms, wraplength=600).grid(row=2, column=1, columnspan=3, sticky="w", padx=8, pady=(4, 0))

        # --- Logs ---
        log_box = ttk.LabelFrame(main, text="5. Nhật ký hoạt động", padding=8)
        log_box.pack(fill=tk.BOTH, expand=True)

        self.txt_log = scrolledtext.ScrolledText(log_box, height=11, font=("Consolas", 9), state=tk.DISABLED)
        self.txt_log.pack(fill=tk.BOTH, expand=True)

    # --- Logging & Helpers ---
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
            self.log("Khởi tạo HupSMSClient thành công (đọc API key từ .env).")
        except HupSMSError as exc:
            self.log(f"LỖI cấu hình API: {exc}")
            messagebox.showerror("Thiếu API Key", str(exc))
            return
        self._refresh_all()

    def _refresh_all(self) -> None:
        self._load_mumu_async()
        self._load_hupsms_async()

    def _load_mumu_async(self) -> None:
        def _worker() -> None:
            try:
                instances = self.mumu.list_instances(only_running=False)
                self.mumu_instances = instances
                labels = [inst.label for inst in instances]
                default_idx = 0
                for idx, inst in enumerate(instances):
                    if inst.is_started and inst.name.lower() == self.cfg.default_instance.lower():
                        default_idx = idx
                        break
                    if inst.is_started:
                        default_idx = idx
                        break

                def _update() -> None:
                    self.cmb_mumu["values"] = labels
                    if labels:
                        self.cmb_mumu.current(default_idx)

                self.after(0, _update)
                running_cnt = sum(1 for i in instances if i.is_started)
                self.log(f"Đã quét MuMu: {len(instances)} máy ảo ({running_cnt} đang chạy).")
            except MuMuError as exc:
                self.log(f"LỖI quét MuMu: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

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

    def _get_selected_mumu(self) -> MuMuInstance | None:
        idx = self.cmb_mumu.current()
        if idx < 0 or idx >= len(self.mumu_instances):
            return None
        return self.mumu_instances[idx]

    def _get_selected_service(self) -> OTPService | None:
        idx = self.cmb_service.current()
        if idx < 0 or idx >= len(self.filtered_services):
            return None
        return self.filtered_services[idx]

    def _focus_selected_mumu(self) -> None:
        inst = self._get_selected_mumu()
        if not inst or not inst.is_started:
            messagebox.showwarning("Chưa có máy ảo đang chạy", "Hãy chọn máy ảo MuMu đang mở.")
            return
        ok = focus_mumu_window(inst.main_wnd)
        self.log(f"Chuyển cửa sổ sang {inst.name}: {'Thành công' if ok else 'Không focus được'}")

    # --- Core Workflow: Buy + Paste + Poll OTP ---
    def _buy_and_paste_async(self) -> None:
        if not self.client:
            return
        inst = self._get_selected_mumu()
        if not inst or not inst.is_started:
            messagebox.showwarning("MuMu chưa sẵn sàng", "Hãy mở máy ảo MuMu và bấm 'Quét MuMu'.")
            return
        svc = self._get_selected_service()
        if not svc:
            messagebox.showwarning("Chưa chọn dịch vụ", "Hãy chọn dịch vụ OTP trước khi mua số.")
            return

        self._stop_poll_event.set()
        self.btn_buy_paste.configure(state=tk.DISABLED, text="ĐANG MUA SỐ...")
        self.btn_paste_otp.configure(state=tk.DISABLED)

        net_val = self.network_var.get()
        network = None if net_val == NETWORK_OPTIONS[0] else net_val
        prefix = self.prefix_var.get().strip() or None
        paste_mode = self.paste_mode_var.get()
        strip_zero = self.strip_zero_var.get()

        def _worker() -> None:
            assert self.client is not None
            try:
                self.log(f"Đang mua số cho {svc.label}...")
                order = self.client.rent_number(service_id=svc.id, network=network, prefix=prefix)
                self.current_order = order
                self.current_otp = None

                formatted_phone = format_phone_for_input(order.phone, strip_leading_zero=strip_zero)
                self.after(0, lambda: self._update_order_ui(order))
                self.log(f"MUA THÀNH CÔNG: {order.phone} (Đơn: {order.order_id} | Giá: {order.price:,}đ)")

                branch_note = self.mumu.paste_text(
                    instance=inst,
                    text=formatted_phone,
                    mode=paste_mode,
                    field_type="phone",
                    clear_first=True,
                    bring_to_front=True,
                )
                self.log(f"ĐÃ DÁN SỐ [{formatted_phone}] vào {inst.name} — {branch_note}")
                self._start_otp_polling(order, inst)
            except (HupSMSError, MuMuError) as exc:
                self.log(f"LỖI: {exc}")
                self.after(0, lambda: messagebox.showerror("Thao tác thất bại", str(exc)))
            finally:
                self.after(0, lambda: self.btn_buy_paste.configure(state=tk.NORMAL, text="MUA SỐ & DÁN VÀO MUMU"))

        threading.Thread(target=_worker, daemon=True).start()

    def _update_order_ui(self, order: RentOrder) -> None:
        self.var_order_id.set(order.order_id)
        self.var_phone.set(order.phone)
        self.var_otp.set("Đang chờ mã OTP...")
        self.var_sms.set("—")
        if order.balance is not None:
            self.lbl_balance.configure(text=f"Số dư: {order.balance:,}đ")
        self.btn_repaste_phone.configure(state=tk.NORMAL)
        self.btn_cancel.configure(state=tk.NORMAL)

    def _start_otp_polling(self, order: RentOrder, inst: MuMuInstance) -> None:
        self._stop_poll_event = threading.Event()

        def _poll() -> None:
            assert self.client is not None
            self.log(f"Bắt đầu chờ OTP cho đơn {order.order_id} (kiểm tra mỗi 3 giây)...")
            try:
                final_status: OrderStatus = self.client.wait_for_otp(
                    order_id=order.order_id,
                    poll_interval=3.0,
                    max_wait_seconds=240,
                    stop_check=self._stop_poll_event.is_set,
                    on_poll=lambda st, n: self.after(
                        0,
                        lambda: self.var_otp.set(f"Đang chờ OTP... (lần {n}, trạng thái: {st.status})"),
                    )
                    if st.status == "pending"
                    else None,
                )
                if self._stop_poll_event.is_set():
                    return

                if final_status.otp:
                    self.current_otp = final_status.otp
                    copy_to_windows_clipboard(final_status.otp)
                    self.after(0, lambda: self.var_otp.set(final_status.otp or ""))
                    self.after(0, lambda: self.var_sms.set(final_status.sms_content or ""))
                    self.after(0, lambda: self.btn_paste_otp.configure(state=tk.NORMAL))
                    self.after(0, lambda: self.btn_cancel.configure(state=tk.DISABLED))
                    self.log(f"NHẬN ĐƯỢC OTP: {final_status.otp} (đã copy vào Clipboard!)")
                    if self.auto_paste_otp_var.get():
                        time.sleep(0.3)
                        note = self.mumu.paste_text(
                            instance=inst,
                            text=final_status.otp,
                            mode=self.paste_mode_var.get(),
                            field_type="otp",
                            clear_first=False,
                            bring_to_front=True,
                        )
                        self.log(f"TỰ ĐỘNG DÁN OTP [{final_status.otp}] vào {inst.name} — {note}")
                else:
                    self.after(0, lambda: self.var_otp.set(f"Kết thúc: {final_status.status}"))
                    self.log(f"Đơn {order.order_id} kết thúc với trạng thái: {final_status.status}")
            except (HupSMSError, MuMuError) as exc:
                self.log(f"LỖI khi chờ OTP: {exc}")

        self._poll_thread = threading.Thread(target=_poll, daemon=True)
        self._poll_thread.start()

    def _repaste_phone_async(self) -> None:
        if not self.current_order:
            return
        inst = self._get_selected_mumu()
        if not inst or not inst.is_started:
            return
        phone_text = format_phone_for_input(self.current_order.phone, self.strip_zero_var.get())
        mode = self.paste_mode_var.get()

        def _worker() -> None:
            try:
                note = self.mumu.paste_text(inst, phone_text, mode=mode, field_type="phone")
                self.log(f"Dán lại SĐT [{phone_text}] vào {inst.name} — {note}")
            except MuMuError as exc:
                self.log(f"LỖI dán lại SĐT: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _paste_otp_async(self) -> None:
        if not self.current_otp:
            return
        inst = self._get_selected_mumu()
        if not inst or not inst.is_started:
            return
        otp = self.current_otp
        mode = self.paste_mode_var.get()

        def _worker() -> None:
            try:
                note = self.mumu.paste_text(inst, otp, mode=mode, field_type="otp", clear_first=False)
                self.log(f"Đã dán OTP [{otp}] vào {inst.name} — {note}")
            except MuMuError as exc:
                self.log(f"LỖI dán OTP: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _cancel_order_async(self) -> None:
        if not self.client or not self.current_order:
            return
        order_id = self.current_order.order_id
        self._stop_poll_event.set()

        def _worker() -> None:
            assert self.client is not None
            try:
                refund = self.client.cancel_order(order_id)
                self.log(f"ĐÃ HỦY ĐƠN {order_id} — Hoàn tiền: {refund:,}đ")
                self.after(0, lambda: self.var_otp.set("Đã hủy đơn"))
                self.after(0, lambda: self.btn_cancel.configure(state=tk.DISABLED))
                self._load_hupsms_async()
            except HupSMSError as exc:
                self.log(f"Không hủy được đơn {order_id}: [{exc.code}] {exc}")
                self.after(0, lambda: messagebox.showwarning("Không hủy được đơn", str(exc)))

        threading.Thread(target=_worker, daemon=True).start()


def main() -> None:
    cfg = load_config()
    app = VBAPHupSMSApp(cfg)
    app.mainloop()


if __name__ == "__main__":
    main()

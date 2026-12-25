"""Parallel Multi-MuMu Macro Runner: each emulator gets its own unique HupSMS number."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from hupsms_client import (
    FATAL_API_CODES,
    HupSMSClient,
    HupSMSError,
    OrderStatus,
    OtpFlowState,
    OtpOrderLogger,
    PhoneAlreadyRegisteredError,
    PhoneBlacklist,
    RentOrder,
)
from mmor_player import MmorPlayer, MmorStep
from mumu_controller import MuMuController, MuMuError, MuMuInstance, copy_to_windows_clipboard, format_phone_for_input
from vbap_smart_macro import IncompleteCornLogoutBlockedError, SmartMacroConfig, VBAPSmartMacro


@dataclass
class EmulatorJobState:
    instance: MuMuInstance
    phase: str = "Sẵn sàng"
    order_id: str = ""
    phone: str = ""
    otp: str = ""
    note: str = ""
    price: int = 0
    balance_after: int | None = None
    is_done: bool = False
    is_error: bool = False


@dataclass(frozen=True)
class MacroOptions:
    service_id: int
    network: str | None = None
    prefix: str | None = None
    paste_mode: str = "auto"  # "auto" | "direct"
    strip_leading_zero: bool = False
    auto_fill_form: bool = True
    fullname: str = ""
    dob: str = ""
    password: str = ""
    auto_click_register: bool = True
    wait_for_otp: bool = True
    auto_paste_otp: bool = True
    auto_click_confirm_otp: bool = False
    post_otp_mode: str = "smart"  # "smart" | "mmor" | "none"
    smart_macro: SmartMacroConfig | None = None
    run_mmor_after_otp: bool = True
    mmor_path: Path | None = None
    mmor_speed: float = 1.0
    mmor_delay_after_otp: float = 0.7
    poll_interval: float = 4.0
    max_wait_seconds: int = 180
    max_phone_retries: int = 5
    fallback_service_ids: tuple[int, ...] = ()
    timeout_switch_threshold: int = 2
    phone_blacklist_path: str = "data/used_phones.json"
    phone_blacklist_ttl_seconds: float = 604800.0
    otp_log_path: str = "logs/otp_orders.jsonl"
    no_number_wait_seconds: float = 15.0
    no_number_max_wait_seconds: float = 60.0
    no_number_max_retries: int = 0
    timeout_retry_cooldown_seconds: float = 5.0
    check_phone_exists_after_submit: bool = True
    rent_stagger_seconds: float = 0.35
    instance_stagger_seconds: float = 0.5
    loops: int = 1
    infinite_loop: bool = False
    loop_delay_seconds: float = 1.0


class MultiMuMuMacroRunner:
    """
    Runs one independent worker thread per MuMu emulator.
    Guarantees every emulator rents a distinct phone number via a synchronized rent lock.
    """

    def __init__(
        self,
        client: HupSMSClient,
        mumu: MuMuController,
        on_state: Callable[[EmulatorJobState], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        on_balance: Callable[[int], None] | None = None,
    ):
        self.client = client
        self.mumu = mumu
        self.on_state = on_state
        self.on_log = on_log
        self.on_balance = on_balance

        self._rent_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._used_phones: set[str] = set()
        self._blacklist_cache: dict[str, PhoneBlacklist] = {}
        self._logger_cache: dict[str, OtpOrderLogger] = {}
        self.states: dict[str, EmulatorJobState] = {}
        self._threads: list[threading.Thread] = []
        self._batch_size: int = 1

    def _get_blacklist(self, options: MacroOptions) -> PhoneBlacklist:
        key = f"{options.phone_blacklist_path}:{options.phone_blacklist_ttl_seconds}"
        with self._rent_lock:
            bl = self._blacklist_cache.get(key)
            if bl is None:
                bl = PhoneBlacklist(
                    path=options.phone_blacklist_path,
                    default_ttl_seconds=options.phone_blacklist_ttl_seconds,
                )
                self._blacklist_cache[key] = bl
            return bl

    def _get_order_logger(self, options: MacroOptions) -> OtpOrderLogger:
        key = options.otp_log_path
        with self._rent_lock:
            lg = self._logger_cache.get(key)
            if lg is None:
                lg = OtpOrderLogger(path=options.otp_log_path)
                self._logger_cache[key] = lg
            return lg

    def _emit_log(self, msg: str) -> None:
        if self.on_log:
            self.on_log(msg)

    def _emit_state(self, state: EmulatorJobState) -> None:
        if self.on_state:
            self.on_state(state)

    def stop_all(self) -> None:
        self._stop_event.set()
        self._emit_log("Đã gửi tín hiệu dừng chờ OTP cho tất cả máy ảo.")

    def is_running(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    def start_batch(self, instances: list[MuMuInstance], options: MacroOptions) -> None:
        """Start parallel macro threads — staggered launch avoids multi-VM CPU/ADB spikes."""
        self._stop_event.clear()
        self._threads = []
        self._batch_size = max(1, len(instances))
        if self._batch_size >= 2:
            from mumu_controller import get_host_free_ram_gb

            free_gb = get_host_free_ram_gb()
            warn_gb = float((getattr(self.mumu, "anti_freeze", None) or {}).get("low_ram_warn_free_gb", 1.2))
            if free_gb is not None and free_gb < warn_gb:
                self._emit_log(
                    f"[Cảnh báo RAM thấp] Máy tính chỉ còn trống {free_gb:.2f} GB RAM khi chạy {self._batch_size} máy ảo "
                    "(dễ gây đơ / ANR). Nên chạy 1 máy/lần hoặc thu nhỏ cửa sổ để ổn định nhất."
                )
        for idx, inst in enumerate(instances):
            start_delay = idx * max(0.0, float(options.instance_stagger_seconds))
            init_phase = f"Chờ khởi động ({start_delay:.1f}s)..." if start_delay > 0 else "Đang khởi chạy..."
            st = EmulatorJobState(instance=inst, phase=init_phase)
            self.states[inst.name] = st
            self._emit_state(st)
            t = threading.Thread(
                target=self._run_single_emulator,
                args=(inst, options, start_delay),
                daemon=True,
                name=f"macro-{inst.name}",
            )
            self._threads.append(t)
            t.start()

    def wait_all(self) -> list[EmulatorJobState]:
        for t in self._threads:
            t.join()
        return list(self.states.values())

    def _rent_unique_number(self, inst_name: str, options: MacroOptions) -> RentOrder:
        """Serialized rent call so concurrent emulators never collide or race."""
        with self._rent_lock:
            order = self.client.rent_number(
                service_id=options.service_id,
                network=options.network,
                prefix=options.prefix,
            )
            self._used_phones.add(order.phone)
            if order.balance is not None and self.on_balance:
                self.on_balance(order.balance)
            if options.rent_stagger_seconds > 0:
                time.sleep(options.rent_stagger_seconds)
            self._emit_log(
                f"[{inst_name}] Đã mua số riêng: {order.phone} (Đơn: {order.order_id}, Giá: {order.price:,}đ)"
            )
            return order

    def _run_single_emulator(self, inst: MuMuInstance, options: MacroOptions, start_delay: float = 0.0) -> None:
        st = self.states[inst.name]
        infinite = bool(options.infinite_loop)
        max_loops = max(1, int(options.loops))
        loop_idx = 0
        consecutive_vm_errors = 0
        try:
            if start_delay > 0 and self._stop_event.wait(start_delay):
                st.phase = "Đã dừng"
                st.is_done = True
                self._emit_state(st)
                return

            max_session_loops = 100000 if infinite else max_loops
            session_deadline = time.monotonic() + 604800.0
            while loop_idx < max_session_loops and time.monotonic() < session_deadline:
                if self._stop_event.is_set():
                    st.phase = "Đã dừng"
                    st.is_done = True
                    self._emit_state(st)
                    return

                loop_idx += 1
                if not infinite and loop_idx > max_loops:
                    break

                loop_tag = f"[Vòng {loop_idx}/∞] " if infinite else (f"[Vòng {loop_idx}/{max_loops}] " if max_loops > 1 else "")
                st.is_error = False
                if infinite or max_loops > 1:
                    self._emit_log(
                        f"[{inst.name}] === BẮT ĐẦU VÒNG {loop_idx}/{'∞' if infinite else max_loops} ==="
                    )

                try:
                    finished_note = self._run_one_cycle(inst, st, options, loop_tag)
                    consecutive_vm_errors = 0
                except IncompleteCornLogoutBlockedError as block_exc:
                    # STRICT RULE: NEVER log out or keep looping when 20-corn drop is unconfirmed!
                    st.phase = f"{loop_tag}GIỮ ĐĂNG NHẬP (CHƯA ĐỦ 20 BẮP)"
                    st.note = str(block_exc)
                    st.is_error = True
                    st.is_done = True
                    self._emit_state(st)
                    self._emit_log(f"[{inst.name}] {loop_tag}{block_exc}")
                    break
                except HupSMSError as api_exc:
                    # Stop looping immediately on fatal account/balance errors
                    if api_exc.code in ("INSUFFICIENT_BALANCE", "MISSING_API_KEY", "INVALID_API_KEY", "UNAUTHORIZED"):
                        raise
                    st.phase = f"{loop_tag}LỖI API"
                    st.note = str(api_exc)
                    st.is_error = True
                    self._emit_state(st)
                    self._emit_log(f"[{inst.name}] {loop_tag}LỖI API: {api_exc}")
                    if not infinite and loop_idx >= max_loops:
                        break
                    if self._stop_event.wait(max(1.0, options.loop_delay_seconds)):
                        break
                    continue
                except MuMuError as vm_exc:
                    consecutive_vm_errors += 1
                    err_txt = str(vm_exc)
                    # Never keep looping blindly if VM is off RegisterScreen or failed 2 consecutive times
                    fatal_vm = ("chưa ở màn hình đăng ký" in err_txt.lower()) or (consecutive_vm_errors >= 2)
                    can_retry = (not fatal_vm) and (infinite or loop_idx < max_loops)
                    st.phase = f"{loop_tag}LỖI VM (sẽ thử lại)" if can_retry else f"{loop_tag}LỖI VM"
                    st.note = err_txt
                    st.is_error = True
                    self._emit_state(st)
                    self._emit_log(f"[{inst.name}] {loop_tag}LỖI VM: {err_txt}")
                    if not can_retry:
                        break
                    if self._stop_event.wait(max(2.0, options.loop_delay_seconds)):
                        break
                    continue

                if finished_note == "STOPPED":
                    return

                has_more = infinite or loop_idx < max_loops
                if has_more:
                    delay = max(0.0, float(options.loop_delay_seconds))
                    st.phase = f"{loop_tag}Nghỉ {delay:.1f}s rồi lặp..."
                    self._emit_state(st)
                    if self._stop_event.wait(delay):
                        st.phase = "Đã dừng"
                        st.is_done = True
                        self._emit_state(st)
                        return

            st.is_done = True
            self._emit_state(st)
        except (HupSMSError, MuMuError) as exc:
            st.phase = "LỖI"
            st.note = str(exc)
            st.is_error = True
            st.is_done = True
            self._emit_state(st)
            self._emit_log(f"[{inst.name}] LỖI: {exc}")
        except Exception as exc:
            st.phase = "LỖI"
            st.note = f"{type(exc).__name__}: {exc}"
            st.is_error = True
            st.is_done = True
            self._emit_state(st)
            self._emit_log(f"[{inst.name}] LỖI KHÔNG MONG ĐỢI: {type(exc).__name__}: {exc}")

    def _run_one_cycle(
        self,
        inst: MuMuInstance,
        st: EmulatorJobState,
        options: MacroOptions,
        loop_tag: str,
    ) -> str:
        # Pre-rent safety guard + anti-freeze setup (disable animations, ANR recovery, PSS memory check)
        self.mumu.connect(inst)
        af = getattr(self.mumu, "anti_freeze", None) or {}
        if bool(af.get("disable_animations_on_connect", True)) and hasattr(self.mumu, "optimize_device_for_low_ram"):
            self.mumu.optimize_device_for_low_ram(inst.serial)

        cur_focus = self.mumu.get_current_focus(inst.serial)
        if bool(af.get("anr_recovery_enabled", True)) and hasattr(self.mumu, "detect_anr_dialog"):
            if self.mumu.detect_anr_dialog(inst.serial, focus_line=cur_focus, read_xml=False):
                anr_res = self.mumu.recover_from_anr(inst)
                self._emit_log(f"[{inst.name}] {loop_tag}Tự phục hồi ANR trước khi chạy: {anr_res}")
                # NEVER call logout_and_open_register blindly on ANR (protects incomplete-corn accounts!)
                cur_focus = self.mumu.get_current_focus(inst.serial)

        if cur_focus and "RegisterScreen" in cur_focus and hasattr(self.mumu, "get_app_pss_mb"):
            max_pss = float(af.get("vbap_max_pss_mb", 550.0))
            pss_mb = self.mumu.get_app_pss_mb(inst.serial)
            if pss_mb is not None and pss_mb > max_pss:
                if bool(af.get("trim_memory_on_health_check", True)):
                    self.mumu.trim_app_memory(inst.serial)
                if bool(af.get("restart_on_high_pss_on_register", True)):
                    self._emit_log(
                        f"[{inst.name}] {loop_tag}VBAP chiếm RAM cao ({pss_mb:.0f} MB > {max_pss:.0f} MB) "
                        "→ khởi động lại app sạch trước khi thuê số để tránh đơ / ANR."
                    )
                    self.mumu.force_stop_and_relaunch(inst)
                    VBAPSmartMacro(self.mumu).logout_and_open_register(inst, stop_check=self._stop_event.is_set)
                    cur_focus = self.mumu.get_current_focus(inst.serial)
                else:
                    self._emit_log(
                        f"[{inst.name}] {loop_tag}VBAP đang chiếm {pss_mb:.0f} MB PSS (> {max_pss:.0f} MB) → đã gọi trim-memory."
                    )

        if cur_focus and "RegisterScreen" not in cur_focus:
            screen_short = cur_focus.split("/")[-1].rstrip("}")
            raise MuMuError(f"Chưa ở màn hình Đăng ký (đang ở {screen_short}) — hủy mua số để tránh tốn tiền.")

        # 0. Auto-fill Register form fields (fullname, dob, password, confirm-password) BEFORE spending money
        if options.auto_fill_form and (options.fullname or options.dob or options.password):
            st.phase = f"{loop_tag}0. Điền form đăng ký..."
            self._emit_state(st)
            form_note = self.mumu.fill_register_profile(
                instance=inst,
                fullname=options.fullname,
                dob=options.dob,
                password=options.password,
            )
            st.note = form_note
            self._emit_log(f"[{inst.name}] {loop_tag}Điền form: {form_note}")

        # 1. Rent unique number + Submit + Poll OTP via fault-tolerant state machine
        if not options.wait_for_otp:
            st.phase = f"{loop_tag}1. Đang mua số..."
            self._emit_state(st)
            order = self._rent_unique_number(inst.name, options)
            st.order_id = order.order_id
            st.phone = order.phone
            st.otp = ""
            st.price = order.price
            st.balance_after = order.balance

            st.phase = f"{loop_tag}2. Đang dán SĐT..."
            self._emit_state(st)
            phone_input = format_phone_for_input(order.phone, strip_leading_zero=options.strip_leading_zero)
            paste_note = self.mumu.paste_text(
                instance=inst,
                text=phone_input,
                mode=options.paste_mode,
                field_type="phone",
                clear_first=True,
                bring_to_front=False,
                copy_clipboard=False,
            )
            st.note = paste_note
            self._emit_log(f"[{inst.name}] {loop_tag}Dán SĐT [{phone_input}] — {paste_note}")
            if options.auto_click_register:
                st.phase = f"{loop_tag}3. Bấm Đăng ký (1 lần duy nhất)..."
                self._emit_state(st)
                shot_key = f"{inst.serial}:{order.order_id}:register.submit"
                reg_res = self.mumu.ui.smart_click(
                    inst,
                    "register.submit",
                    timeout=3.5,
                    prefer_bottom=True,
                    allow_hide_keyboard=True,
                    expect_appear="otp.input",
                    verify_timeout=2.2,
                    single_shot=True,
                    single_shot_key=shot_key,
                    on_log=lambda m: self._emit_log(f"[{inst.name}] {loop_tag}{m}"),
                )
                if reg_res.ok:
                    btn_note = reg_res.message
                elif reg_res.tier_used == 0:
                    btn_note = self.mumu.tap_button(
                        instance=inst,
                        button_texts=("Đăng ký", "Tiếp tục", "Gửi mã", "Gửi OTP"),
                        hide_keyboard=True,
                        min_y_ratio=0.4375,
                    )
                else:
                    btn_note = reg_res.message
                if btn_note:
                    st.note = btn_note
                    self._emit_log(f"[{inst.name}] {loop_tag}{btn_note}")
            st.phase = f"{loop_tag}Hoàn tất dán SĐT"
            self._emit_state(st)
            return "OK"

        blacklist = self._get_blacklist(options)
        order_logger = self._get_order_logger(options)

        def _on_rent(order: RentOrder, attempt: int) -> None:
            with self._rent_lock:
                self._used_phones.add(order.phone)
            if order.balance is not None and self.on_balance:
                self.on_balance(order.balance)
            st.order_id = order.order_id
            st.phone = order.phone
            st.otp = ""
            st.price = order.price
            st.balance_after = order.balance
            self._emit_state(st)
            self._emit_log(
                f"[{inst.name}] {loop_tag}Đã mua số riêng (lần {attempt}): {order.phone} "
                f"(Đơn: {order.order_id}, Giá: {order.price:,}đ)"
            )

        def _submit_phone_cb(order: RentOrder) -> str:
            st.phase = f"{loop_tag}2. Đang dán SĐT..."
            self._emit_state(st)
            phone_input = format_phone_for_input(order.phone, strip_leading_zero=options.strip_leading_zero)
            paste_note = self.mumu.paste_text(
                instance=inst,
                text=phone_input,
                mode=options.paste_mode,
                field_type="phone",
                clear_first=True,
                bring_to_front=False,
                copy_clipboard=False,
            )
            st.note = paste_note
            self._emit_log(f"[{inst.name}] {loop_tag}Dán SĐT [{phone_input}] — {paste_note}")
            if options.auto_click_register:
                st.phase = f"{loop_tag}3. Bấm Đăng ký (1 lần duy nhất)..."
                self._emit_state(st)
                self.mumu.hide_keyboard_if_shown(inst.serial)

                def _otp_or_server_responded() -> bool:
                    try:
                        x = self.mumu.dump_ui_xml(inst.serial, timeout=3, retries=1, compressed=True)
                        lx = x.lower()
                        if "otp-input-container" in lx or "nhập mã xác minh" in lx:
                            return True
                        if any(k in lx for k in ("đã tồn tại", "đã được đăng ký", "already exists", "already registered")):
                            return True
                    except Exception:
                        pass
                    return False

                shot_key = f"{inst.serial}:{order.order_id}:register.submit"
                reg_res = self.mumu.ui.smart_click(
                    inst,
                    "register.submit",
                    timeout=3.5,
                    prefer_bottom=True,
                    allow_hide_keyboard=True,
                    expect_appear="otp.input",
                    verify_fn=_otp_or_server_responded,
                    verify_timeout=2.2,
                    single_shot=True,
                    single_shot_key=shot_key,
                    on_log=lambda m: self._emit_log(f"[{inst.name}] {loop_tag}{m}"),
                )
                if reg_res.ok:
                    btn_note = reg_res.message
                elif reg_res.tier_used == 0:
                    # Only fallback when register.submit selector was never found at all (never double-click!)
                    btn_note = self.mumu.tap_button(
                        instance=inst,
                        button_texts=("Đăng ký", "Tiếp tục", "Gửi mã", "Gửi OTP"),
                        hide_keyboard=False,
                        min_y_ratio=0.4375,
                    )
                else:
                    btn_note = reg_res.message
                if btn_note:
                    st.note = btn_note
                    self._emit_log(f"[{inst.name}] {loop_tag}{btn_note}")
                else:
                    st.note = "Đã dán SĐT (không thấy nút Đăng ký)"
                    self._emit_log(f"[{inst.name}] {loop_tag}Không tìm thấy nút 'Đăng ký' — bạn có thể bấm tay.")
                if options.check_phone_exists_after_submit:
                    dup_reason = self.mumu.check_phone_already_registered(inst, timeout_seconds=3.5)
                    if dup_reason:
                        raise PhoneAlreadyRegisteredError(dup_reason)
            return "OK"

        def _on_flow_state(flow_state: OtpFlowState, msg: str) -> None:
            phase_labels = {
                OtpFlowState.RENT_NUMBER: "1. Đang mua số...",
                OtpFlowState.WAITING_STOCK: "1b. Kho hết số — đang chờ số...",
                OtpFlowState.CHECK_BLACKLIST: "1b. Số trùng blacklist — đổi số...",
                OtpFlowState.WAIT_OTP: "4. Chờ mã OTP...",
                OtpFlowState.PHONE_ALREADY_EXISTS: "3b. SĐT đã có TK — hủy & đổi số...",
                OtpFlowState.OTP_TIMEOUT: "4b. Timeout OTP 3p — hủy & đổi số...",
                OtpFlowState.ORDER_EXPIRED: "4b. Đơn hết hạn — đổi số...",
                OtpFlowState.CANCEL_ORDER: "4c. Đang hủy đơn hoàn tiền...",
                OtpFlowState.SWITCH_SERVICE: "1c. Chuyển service dự phòng...",
            }
            if flow_state in phase_labels:
                st.phase = f"{loop_tag}{phase_labels[flow_state]}"
                if flow_state == OtpFlowState.WAITING_STOCK:
                    st.note = msg
                self._emit_state(st)
            if flow_state not in (OtpFlowState.SUBMIT_PHONE, OtpFlowState.SUCCESS):
                self._emit_log(f"[{inst.name}] {loop_tag}[{flow_state.value}] {msg}")

        def _on_poll(order_st: OrderStatus, attempt: int) -> None:
            if order_st.status == "pending":
                st.phase = f"{loop_tag}4. Chờ OTP (lần {attempt})..."
                self._emit_state(st)

        def _before_rent_retry(_attempt: int, reason: OtpFlowState) -> None:
            st.phase = f"{loop_tag}1a. Quay lại form đăng ký ({reason.value})..."
            self._emit_state(st)
            self.mumu.ensure_register_screen_for_retry(
                inst,
                fullname=options.fullname if options.auto_fill_form else "",
                dob=options.dob if options.auto_fill_form else "",
                password=options.password if options.auto_fill_form else "",
            )

        otp_result = self.client.acquire_otp_with_retry(
            service_id=options.service_id,
            submit_phone=_submit_phone_cb,
            network=options.network,
            prefix=options.prefix,
            otp_timeout_seconds=options.max_wait_seconds,
            poll_interval_seconds=options.poll_interval,
            max_phone_retries=options.max_phone_retries,
            fallback_service_ids=options.fallback_service_ids,
            timeout_switch_threshold=options.timeout_switch_threshold,
            blacklist=blacklist,
            blacklist_ttl_seconds=options.phone_blacklist_ttl_seconds,
            order_logger=order_logger,
            stop_check=self._stop_event.is_set,
            on_state=_on_flow_state,
            on_poll=_on_poll,
            on_rent=_on_rent,
            rent_lock=self._rent_lock,
            rent_stagger_seconds=options.rent_stagger_seconds,
            cancel_on_stop=False,
            no_number_wait_seconds=options.no_number_wait_seconds,
            no_number_max_wait_seconds=options.no_number_max_wait_seconds,
            no_number_max_retries=options.no_number_max_retries,
            timeout_retry_cooldown_seconds=options.timeout_retry_cooldown_seconds,
            before_rent_retry=_before_rent_retry,
        )

        if otp_result.balance_after is not None:
            st.balance_after = otp_result.balance_after
            if self.on_balance:
                self.on_balance(otp_result.balance_after)

        if otp_result.state == OtpFlowState.STOPPED:
            st.phase = f"{loop_tag}Đã dừng chờ"
            st.is_done = True
            self._emit_state(st)
            return "STOPPED"

        if not otp_result.success or not otp_result.otp:
            if otp_result.error_code in FATAL_API_CODES:
                raise HupSMSError(otp_result.message, code=otp_result.error_code)
            st.phase = f"{loop_tag}Kết thúc ({otp_result.state.value})"
            st.note = f"{otp_result.message} | Hoàn: {otp_result.total_refund:,}đ"
            self._emit_state(st)
            self._emit_log(
                f"[{inst.name}] {loop_tag}Không lấy được OTP ({otp_result.error_code or otp_result.state.value}) "
                f"| Tổng hoàn: {otp_result.total_refund:,}đ"
            )
            return "NO_OTP"

        final_status = otp_result.status
        assert final_status is not None
        if otp_result.order is not None:
            st.order_id = otp_result.order.order_id
            st.phone = otp_result.order.phone
            st.price = otp_result.order.price
        st.otp = otp_result.otp
        if self._batch_size == 1 or not options.auto_paste_otp:
            copy_to_windows_clipboard(otp_result.otp)
        self._emit_log(
            f"[{inst.name}] {loop_tag}NHẬN OTP: {otp_result.otp} "
            f"(lần {len(otp_result.attempts)}, hoàn {otp_result.total_refund:,}đ) "
            f"({final_status.sms_content or ''})"
        )
        if options.auto_paste_otp:
            st.phase = f"{loop_tag}5. Đang dán OTP..."
            self._emit_state(st)
            otp_note = self.mumu.paste_text(
                instance=inst,
                text=final_status.otp,
                mode=options.paste_mode,
                field_type="otp",
                clear_first=False,
                bring_to_front=False,
                copy_clipboard=False,
            )
            st.note = f"OTP {final_status.otp} — {otp_note}"
            self._emit_log(f"[{inst.name}] {loop_tag}Đã dán OTP [{final_status.otp}] — {otp_note}")
            if options.auto_click_confirm_otp:
                self.mumu.hide_keyboard_if_shown(inst.serial)
                c_res = self.mumu.ui.click_element(
                    inst,
                    "otp.confirm_button",
                    timeout=2.5,
                    allow_ratio_fallback=False,
                    prefer_bottom=True,
                )
                if c_res.ok:
                    self._emit_log(f"[{inst.name}] {loop_tag}{c_res.message}")

            # 6. Verify OTP succeeded, then run Smart Macro or MuMu .mmor macro
            should_post = (
                (options.post_otp_mode == "smart" and options.smart_macro is not None)
                or (options.post_otp_mode == "mmor" and options.run_mmor_after_otp and options.mmor_path)
            )
            if should_post:
                from vbap_smart_macro import load_perf_config

                perf = load_perf_config()
                st.phase = f"{loop_tag}6. Xác nhận qua OTP..."
                self._emit_state(st)
                ok_otp, confirm_note = self.mumu.wait_until_otp_confirmed(
                    inst,
                    timeout_seconds=18.0,
                    poll_interval=float(perf.get("otp_confirm_poll_interval", 0.25)),
                    stop_check=self._stop_event.is_set,
                )
                self._emit_log(f"[{inst.name}] {loop_tag}{confirm_note}")
                if ok_otp and not self._stop_event.is_set():
                    time.sleep(float(perf.get("post_otp_delay", options.mmor_delay_after_otp)))
                    if options.post_otp_mode == "smart" and options.smart_macro is not None:
                        smart = VBAPSmartMacro(self.mumu)
                        cycle_smart_cfg = replace(
                            options.smart_macro,
                            account_phone=st.phone,
                            account_order_id=st.order_id,
                        )

                        def _on_smart(phase_text: str) -> None:
                            st.phase = f"{loop_tag}7. {phase_text}"
                            self._emit_state(st)
                            self._emit_log(f"[{inst.name}] {loop_tag}{phase_text}")

                        res = smart.run(
                            inst,
                            cycle_smart_cfg,
                            stop_check=self._stop_event.is_set,
                            on_step=_on_smart,
                        )
                        st.note = res
                        st.phase = f"{loop_tag}XONG (Trọn gói)" if not self._stop_event.is_set() else "Đã dừng Macro"
                        self._emit_state(st)
                        self._emit_log(f"[{inst.name}] {loop_tag}{res}")
                        return "OK"

                    assert options.mmor_path is not None
                    player = MmorPlayer(self.mumu)
                    mmor_name = options.mmor_path.stem

                    def _on_mmor_step(idx: int, total: int, _step: MmorStep) -> None:
                        st.phase = f"{loop_tag}7. Macro {mmor_name} ({idx}/{total})"
                        self._emit_state(st)

                    self._emit_log(
                        f"[{inst.name}] {loop_tag}Bắt đầu chạy macro [{options.mmor_path.name}] (tốc độ {options.mmor_speed}x)..."
                    )
                    mmor_result = player.play(
                        instance=inst,
                        mmor_path=options.mmor_path,
                        speed=options.mmor_speed,
                        stop_check=self._stop_event.is_set,
                        on_progress=_on_mmor_step,
                    )
                    st.note = mmor_result
                    st.phase = f"{loop_tag}XONG (OTP + Macro)" if not self._stop_event.is_set() else "Đã dừng Macro"
                    self._emit_state(st)
                    self._emit_log(f"[{inst.name}] {loop_tag}{mmor_result}")
                    return "OK"
                else:
                    st.note = f"OTP {final_status.otp} — {confirm_note}"
        st.phase = f"{loop_tag}XONG (Có OTP)"
        self._emit_state(st)
        return "OK"

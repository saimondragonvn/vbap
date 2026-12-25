"""CLI entrypoint for single or parallel multi-MuMu HupSMS OTP automation."""

from __future__ import annotations

import argparse
import sys

from pathlib import Path

from config import load_config
from hupsms_client import HupSMSClient, HupSMSError
from macro_runner import MacroOptions, MultiMuMuMacroRunner
from mmor_player import DEFAULT_MMOR_DIR, MmorPlayer
from mumu_controller import MuMuController, MuMuError, MuMuInstance
from vbap_smart_macro import (
    DEFAULT_POST_FILE,
    SmartMacroConfig,
    VBAPSmartMacro,
    load_default_post_text,
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="VBAP Multi-MuMu Macro: Mỗi máy ảo MuMu mua 1 số HupSMS riêng")
    p.add_argument("--balance", action="store_true", help="Kiểm tra số dư HupSMS")
    p.add_argument("--services", metavar="KEYWORD", nargs="?", const="", help="Liệt kê dịch vụ OTP (VD: VBAP)")
    p.add_argument("--list-mumu", action="store_true", help="Liệt kê các máy ảo MuMuPlayer 12")
    p.add_argument("--buy", action="store_true", help="Chạy macro mua số & dán vào máy ảo chọn (--mumu)")
    p.add_argument("--macro-all", action="store_true", help="Chạy macro song song cho TẤT CẢ máy ảo MuMu đang mở (mỗi máy 1 số)")
    p.add_argument("--service-id", type=int, help="ID dịch vụ HupSMS (VD: 180205 cho VBAP Server 247)")
    p.add_argument("--mumu", type=str, default=None, help="Tên/index máy ảo (hoặc nhiều máy cách nhau bằng dấu phẩy: vbap1,vbap2)")
    p.add_argument("--network", type=str, default=None, help="Nhà mạng: viettel, mobifone, vinaphone...")
    p.add_argument("--prefix", type=str, default=None, help="Đầu số mong muốn, VD: 090,091")
    p.add_argument("--mode", choices=("auto", "direct"), default="auto", help="auto: tự tìm register-phone; direct: dán vào ô đang focus")
    p.add_argument("--strip-zero", action="store_true", help="Bỏ số 0 đầu (dùng khi app có sẵn +84)")
    p.add_argument("--no-auto-register", action="store_true", help="Không tự bấm nút 'Đăng ký' sau khi dán SĐT")
    p.add_argument("--no-fill-form", action="store_true", help="Không tự điền Họ tên / Ngày sinh / Mật khẩu trước khi mua số")
    p.add_argument("--fill-only", action="store_true", help="Chỉ điền thử Form Đăng ký (0đ, không mua số)")
    p.add_argument("--fullname", type=str, default=None, help="Họ tên điền vào form (mặc định lấy từ .env)")
    p.add_argument("--dob", type=str, default=None, help="Ngày sinh DD/MM/YYYY (mặc định lấy từ .env)")
    p.add_argument("--password", type=str, default=None, help="Mật khẩu điền vào form (mặc định lấy từ .env)")
    p.add_argument("--wait-otp", action="store_true", help="Chờ lấy mã OTP sau khi mua số")
    p.add_argument("--auto-paste-otp", action="store_true", help="Tự dán mã OTP vào MuMu khi nhận được")
    p.add_argument("--otp-timeout", type=int, default=None, help="Ngưỡng timeout chờ OTP tính bằng giây (mặc định từ .env: 180)")
    p.add_argument("--poll-interval", type=float, default=None, help="Chu kỳ gọi /check tính bằng giây (mặc định từ .env: 4)")
    p.add_argument("--max-phone-retries", type=int, default=None, help="Số lần đổi số tối đa khi timeout/trùng TK (mặc định từ .env: 5)")
    p.add_argument("--fallback-services", type=str, default=None, help="Danh sách serviceId dự phòng, VD: 34")
    p.add_argument("--no-number-wait", type=float, default=None, help="Giây chờ ban đầu khi kho hết số (mặc định: 15)")
    p.add_argument("--no-number-retries", type=int, default=None, help="Số vòng chờ tối đa khi kho hết số (mặc định: 0 = chờ vô hạn đến khi có số)")
    p.add_argument("--mmor", type=str, default=None, help="Tên hoặc đường dẫn file macro .mmor (VD: VBAP(1).mmor)")
    p.add_argument("--mmor-speed", type=float, default=1.0, help="Tốc độ chạy macro .mmor (mặc định: 1.0)")
    p.add_argument("--no-mmor", action="store_true", help="Không tự chạy macro .mmor sau khi xác nhận OTP")
    p.add_argument("--run-mmor-only", action="store_true", help="Chỉ chạy file macro .mmor cho các máy ảo đang mở")
    p.add_argument("--smart-macro-only", action="store_true", help="Chỉ chạy Smart Macro (Đổi AVT + Doanh nghiệp + Địa điểm, 0đ)")
    p.add_argument("--company", type=str, default=None, help="Tên Doanh nghiệp/Tổ chức (mặc định: Doanh Nghiệp Khác)")
    p.add_argument("--location", type=str, default=None, help="Tên Địa danh (mặc định: Hà Nội)")
    p.add_argument("--no-avatar", action="store_true", help="Bỏ qua bước đổi ảnh đại diện trong Smart Macro")
    p.add_argument("--no-post", action="store_true", help="Bỏ qua bước đăng bài trong Smart Macro")
    p.add_argument("--post-image", type=int, default=5, help="Số thứ tự ảnh trong thư viện khi đăng bài (mặc định: 5)")
    p.add_argument("--post-file", type=str, default=None, help="File txt chứa nội dung bài đăng (mặc định: data/post_content.txt)")
    p.add_argument("--target-user", type=str, default=None, help="Tên user cần tìm & thả bắp (mặc định lấy từ .env: giahoaino1)")
    p.add_argument("--target-post-url", type=str, default=None, help="Deep Link bài viết mục tiêu để mở thẳng thả 20 bắp")
    p.add_argument("--corn-amount", type=int, default=None, choices=(5, 10, 20, 50, 100), help="Số bắp muốn thả (mặc định: 20)")
    p.add_argument("--no-corn", action="store_true", help="Bỏ qua bước tìm user & thả bắp trong Smart Macro")
    p.add_argument("--corn-only", action="store_true", help="Chỉ tìm user & thả bắp bài viết mới nhất")
    p.add_argument("--no-logout", action="store_true", help="Không tự đăng xuất -> Vào làng -> Tạo tài khoản ở cuối vòng")
    p.add_argument("--logout-only", action="store_true", help="Chỉ Đăng xuất -> Vào làng -> Tạo tài khoản")
    p.add_argument("--loops", type=int, default=1, help="Số vòng lặp tạo tài khoản liên tiếp trên mỗi máy (mặc định: 1)")
    p.add_argument("--infinite", action="store_true", help="Lặp vô hạn cho đến khi dừng tay hoặc hết số dư HupSMS")
    p.add_argument("--loop-delay", type=float, default=1.0, help="Số giây nghỉ giữa 2 vòng lặp (mặc định: 1.0)")
    p.add_argument("--cancel", metavar="ORDER_ID", help="Hủy đơn thuê số theo orderId")
    return p


def select_instances(controller: MuMuController, target: str | None, all_running: bool) -> list[MuMuInstance]:
    running = controller.list_instances(only_running=True)
    if not running:
        raise MuMuError("Không có máy ảo MuMu nào đang chạy.")
    if all_running:
        return running
    if not target:
        return [running[0]]

    wanted = [part.strip().lower() for part in target.split(",") if part.strip()]
    selected: list[MuMuInstance] = []
    for w in wanted:
        match = next((i for i in running if i.name.lower() == w or i.index == w), None)
        if not match:
            raise MuMuError(f"Không tìm thấy máy ảo đang chạy khớp '{w}'. Đang chạy: {[i.name for i in running]}")
        selected.append(match)
    return selected


def main() -> int:
    args = build_parser().parse_args()
    cfg = load_config()
    mumu = MuMuController(cfg.adb_path, cfg.mumu_manager_path)

    try:
        if args.list_mumu:
            for inst in mumu.list_instances(only_running=False):
                print(inst.label)
            return 0

        client = HupSMSClient(cfg.api_key, cfg.base_url)

        if args.balance:
            print(f"So du HupSMS: {client.get_balance():,} VND")

        if args.services is not None:
            services = client.find_services(args.services)
            print(f"Tim thay {len(services)} dich vu (tu khoa='{args.services}'):")
            for s in services[:50]:
                print(f"  ID={s.id:<6} | {s.server:<12} | {s.price:>6,}d | {s.name}")

        if args.cancel:
            refund = client.cancel_order(args.cancel)
            print(f"Da huy don {args.cancel} | Hoan tien: {refund:,} VND")
            return 0

        if args.fill_only:
            targets = select_instances(mumu, args.mumu, all_running=args.macro_all or not args.mumu)
            fn = args.fullname if args.fullname is not None else cfg.default_fullname
            dob = args.dob if args.dob is not None else cfg.default_dob
            pw = args.password if args.password is not None else cfg.default_password
            for inst in targets:
                note = mumu.fill_register_profile(inst, fn, dob, pw)
                print(f"[{inst.name}] {note}")
            return 0

        if args.logout_only:
            targets = select_instances(mumu, args.mumu, all_running=args.macro_all or not args.mumu)
            smart = VBAPSmartMacro(mumu)
            for inst in targets:
                res = smart.logout_and_open_register(inst)
                print(f"[{inst.name}] {res}")
            return 0

        if args.corn_only:
            targets = select_instances(mumu, args.mumu, all_running=args.macro_all or not args.mumu)
            smart_cfg = SmartMacroConfig(
                drop_corn=True,
                target_user=args.target_user if args.target_user is not None else cfg.default_target_user,
                target_post_url=args.target_post_url if args.target_post_url is not None else cfg.default_target_post_url,
                corn_amount=args.corn_amount if args.corn_amount is not None else cfg.default_corn_amount,
            )
            smart = VBAPSmartMacro(mumu)
            for inst in targets:
                res = smart.drop_corn_on_user(inst, smart_cfg)
                print(f"[{inst.name}] {res}")
            return 0

        if args.smart_macro_only:
            targets = select_instances(mumu, args.mumu, all_running=args.macro_all or not args.mumu)
            post_text = load_default_post_text(Path(args.post_file) if args.post_file else None)
            smart_cfg = SmartMacroConfig(
                display_name=args.fullname if args.fullname is not None else cfg.default_fullname,
                change_avatar=not args.no_avatar,
                randomize_avatar=True,
                company=args.company if args.company is not None else cfg.default_company,
                location=args.location if args.location is not None else cfg.default_location,
                save_profile=True,
                create_post=not args.no_post,
                post_text=post_text,
                post_image_number=args.post_image,
                drop_corn=not args.no_corn,
                target_user=args.target_user if args.target_user is not None else cfg.default_target_user,
                target_post_url=args.target_post_url if args.target_post_url is not None else cfg.default_target_post_url,
                corn_amount=args.corn_amount if args.corn_amount is not None else cfg.default_corn_amount,
                logout_and_recreate=not args.no_logout,
            )
            smart = VBAPSmartMacro(mumu)
            for inst in targets:
                res = smart.run(inst, smart_cfg, on_step=lambda msg, n=inst.name: print(f"[{n}] {msg}"))
                print(f"[{inst.name}] XONG: {res}")
            return 0

        if args.run_mmor_only:
            targets = select_instances(mumu, args.mumu, all_running=args.macro_all or not args.mumu)
            mmor_arg = args.mmor or cfg.default_mmor_script
            mmor_path = Path(mmor_arg) if Path(mmor_arg).exists() else (DEFAULT_MMOR_DIR / mmor_arg)
            player = MmorPlayer(mumu)
            for inst in targets:
                res = player.play(inst, mmor_path, speed=args.mmor_speed)
                print(f"[{inst.name}] {res}")
            return 0

        if args.buy or args.macro_all:
            if not args.service_id:
                raise HupSMSError("Vui lòng truyền --service-id (xem bằng --services VBAP)", code="MISSING_SERVICE_ID")
            targets = select_instances(mumu, args.mumu, all_running=args.macro_all)
            mmor_arg = args.mmor or cfg.default_mmor_script
            candidate_mmor = Path(mmor_arg) if Path(mmor_arg).exists() else (DEFAULT_MMOR_DIR / mmor_arg)
            mmor_path = candidate_mmor if (not args.no_mmor and candidate_mmor.exists()) else None
            options = MacroOptions(
                service_id=args.service_id,
                network=args.network,
                prefix=args.prefix,
                paste_mode=args.mode,
                strip_leading_zero=args.strip_zero,
                auto_fill_form=not args.no_fill_form,
                fullname=args.fullname if args.fullname is not None else cfg.default_fullname,
                dob=args.dob if args.dob is not None else cfg.default_dob,
                password=args.password if args.password is not None else cfg.default_password,
                auto_click_register=not args.no_auto_register,
                wait_for_otp=args.wait_otp or args.macro_all,
                auto_paste_otp=args.auto_paste_otp or args.macro_all,
                post_otp_mode="none" if args.no_mmor else ("mmor" if args.mmor else "smart"),
                smart_macro=SmartMacroConfig(
                    display_name=args.fullname if args.fullname is not None else cfg.default_fullname,
                    change_avatar=not args.no_avatar,
                    randomize_avatar=True,
                    company=args.company if args.company is not None else cfg.default_company,
                    location=args.location if args.location is not None else cfg.default_location,
                    save_profile=True,
                    create_post=not args.no_post,
                    post_text=load_default_post_text(Path(args.post_file) if args.post_file else None),
                    post_image_number=args.post_image,
                    drop_corn=not args.no_corn,
                    target_user=args.target_user if args.target_user is not None else cfg.default_target_user,
                    target_post_url=args.target_post_url if args.target_post_url is not None else cfg.default_target_post_url,
                    corn_amount=args.corn_amount if args.corn_amount is not None else cfg.default_corn_amount,
                    logout_and_recreate=not args.no_logout,
                ),
                run_mmor_after_otp=mmor_path is not None and bool(args.mmor),
                mmor_path=mmor_path,
                mmor_speed=args.mmor_speed,
                poll_interval=args.poll_interval if args.poll_interval is not None else cfg.poll_interval_seconds,
                max_wait_seconds=args.otp_timeout if args.otp_timeout is not None else cfg.otp_timeout_seconds,
                max_phone_retries=args.max_phone_retries if args.max_phone_retries is not None else cfg.max_phone_retries,
                fallback_service_ids=(
                    tuple(int(x.strip()) for x in args.fallback_services.split(",") if x.strip().isdigit())
                    if args.fallback_services is not None
                    else cfg.fallback_service_ids
                ),
                timeout_switch_threshold=cfg.timeout_switch_threshold,
                phone_blacklist_path=cfg.phone_blacklist_path,
                phone_blacklist_ttl_seconds=cfg.phone_blacklist_ttl_seconds,
                otp_log_path=cfg.otp_log_path,
                no_number_wait_seconds=args.no_number_wait if args.no_number_wait is not None else cfg.no_number_wait_seconds,
                no_number_max_wait_seconds=cfg.no_number_max_wait_seconds,
                no_number_max_retries=args.no_number_retries if args.no_number_retries is not None else cfg.no_number_max_retries,
                timeout_retry_cooldown_seconds=cfg.timeout_retry_cooldown_seconds,
                loops=max(1, args.loops),
                infinite_loop=args.infinite,
                loop_delay_seconds=max(0.0, args.loop_delay),
            )
            runner = MultiMuMuMacroRunner(client, mumu, on_log=print)
            runner.start_batch(targets, options)
            results = runner.wait_all()
            print("\n=== TONG KET MACRO ===")
            for r in results:
                print(f"  [{r.instance.name}] {r.phase} | SĐT={r.phone} | OTP={r.otp or '-'} | {r.note}")
            return 0

        if not any([args.balance, args.services is not None, args.list_mumu, args.buy, args.macro_all, args.cancel]):
            build_parser().print_help()
        return 0
    except (HupSMSError, MuMuError) as exc:
        print(f"LOI: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

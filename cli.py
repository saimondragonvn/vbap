"""CLI entrypoint for HupSMS OTP -> MuMuPlayer 12 automation."""

from __future__ import annotations

import argparse
import sys

from config import load_config
from hupsms_client import HupSMSClient, HupSMSError
from mumu_controller import MuMuController, MuMuError, format_phone_for_input


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="VBAP Tool: Mua số HupSMS & dán vào máy ảo MuMuPlayer 12")
    p.add_argument("--balance", action="store_true", help="Kiểm tra số dư HupSMS")
    p.add_argument("--services", metavar="KEYWORD", nargs="?", const="", help="Liệt kê dịch vụ OTP (lọc theo từ khóa, VD: VBAP)")
    p.add_argument("--list-mumu", action="store_true", help="Liệt kê các máy ảo MuMuPlayer 12")
    p.add_argument("--buy", action="store_true", help="Mua số mới và dán sang máy ảo MuMu đang mở")
    p.add_argument("--service-id", type=int, help="ID dịch vụ HupSMS (lấy từ --services VBAP)")
    p.add_argument("--mumu", type=str, default=None, help="Tên hoặc index máy ảo MuMu (mặc định: đang chạy đầu tiên / vbap1)")
    p.add_argument("--network", type=str, default=None, help="Nhà mạng: viettel, mobifone, vinaphone...")
    p.add_argument("--prefix", type=str, default=None, help="Đầu số mong muốn, VD: 090,091")
    p.add_argument("--mode", choices=("auto", "direct"), default="auto", help="auto: tự tìm ô SĐT; direct: dán vào ô đang focus")
    p.add_argument("--strip-zero", action="store_true", help="Bỏ số 0 đầu (dùng khi app có sẵn +84)")
    p.add_argument("--wait-otp", action="store_true", help="Chờ lấy mã OTP sau khi mua số")
    p.add_argument("--auto-paste-otp", action="store_true", help="Tự dán mã OTP vào MuMu khi nhận được")
    p.add_argument("--cancel", metavar="ORDER_ID", help="Hủy đơn thuê số theo orderId")
    return p


def select_mumu(controller: MuMuController, target: str | None):
    running = controller.list_instances(only_running=True)
    if not running:
        raise MuMuError("Không có máy ảo MuMu nào đang chạy.")
    if not target:
        return running[0]
    t = target.strip().lower()
    for inst in running:
        if inst.name.lower() == t or inst.index == t:
            return inst
    raise MuMuError(f"Không tìm thấy máy ảo đang chạy khớp '{target}'. Đang chạy: {[i.name for i in running]}")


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
            bal = client.get_balance()
            print(f"So du HupSMS: {bal:,} VND")

        if args.services is not None:
            services = client.find_services(args.services)
            print(f"Tim thay {len(services)} dich vu (tu khoa='{args.services}'):")
            for s in services[:50]:
                print(f"  ID={s.id:<6} | {s.server:<12} | {s.price:>6,}d | {s.name}")

        if args.cancel:
            refund = client.cancel_order(args.cancel)
            print(f"Da huy don {args.cancel} | Hoan tien: {refund:,} VND")
            return 0

        if args.buy:
            if not args.service_id:
                raise HupSMSError("Vui lòng truyền --service-id (xem bằng --services VBAP)", code="MISSING_SERVICE_ID")
            inst = select_mumu(mumu, args.mumu or cfg.default_instance)
            order = client.rent_number(args.service_id, network=args.network, prefix=args.prefix)
            phone_input = format_phone_for_input(order.phone, strip_leading_zero=args.strip_zero)
            print(f"Da mua so: {order.phone} | orderId={order.order_id} | gia={order.price:,}d | con lai={order.balance:,}d")
            note = mumu.paste_text(inst, phone_input, mode=args.mode, field_type="phone")
            print(f"Da dan vao MuMu [{inst.name}]: {note}")

            if args.wait_otp:
                print("Dang cho ma OTP...")
                st = client.wait_for_otp(order.order_id, poll_interval=3.0, max_wait_seconds=240)
                print(f"Ket qua OTP: status={st.status} | otp={st.otp} | sms={st.sms_content}")
                if st.otp and args.auto_paste_otp:
                    otp_note = mumu.paste_text(inst, st.otp, mode=args.mode, field_type="otp", clear_first=False)
                    print(f"Da dan OTP vao MuMu [{inst.name}]: {otp_note}")

        if not any([args.balance, args.services is not None, args.list_mumu, args.buy, args.cancel]):
            build_parser().print_help()
        return 0
    except (HupSMSError, MuMuError) as exc:
        print(f"LOI: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Unit tests for fault-tolerant HupSMS OTP client, state machine, blacklist, and reconciliation logs."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
import urllib.parse
from collections import deque
from email.message import Message
from pathlib import Path
from typing import Any

from hupsms_client import (
    HupSMSClient,
    HupSMSError,
    OtpFlowState,
    OtpOrderLogger,
    PhoneAlreadyRegisteredError,
    PhoneBlacklist,
    acquire_otp_with_retry,
    normalize_phone,
)


class FakeClock:
    """Deterministic monotonic/wall clock so 180s timeout tests execute instantly."""

    def __init__(self, start_epoch: float = 1_700_000_000.0):
        self.mono = 0.0
        self.wall = start_epoch
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall

    def sleep(self, seconds: float) -> None:
        dt = max(0.0, float(seconds))
        self.sleeps.append(dt)
        self.mono += dt
        self.wall += dt


class FakeHTTPResponse:
    def __init__(self, payload: dict[str, Any]):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> FakeHTTPResponse:
        return self

    def __exit__(self, *args: Any) -> bool:
        return False


def make_http_error(
    status: int,
    payload: dict[str, Any] | None = None,
    raw_body: str = "",
    retry_after: str | None = None,
) -> urllib.error.HTTPError:
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    body = json.dumps(payload).encode("utf-8") if payload is not None else raw_body.encode("utf-8")
    return urllib.error.HTTPError(
        url="https://hupsms.com/api/v1/mock",
        code=status,
        msg="MockError",
        hdrs=headers,
        fp=io.BytesIO(body),
    )


class MockRouter:
    """Queues mock responses/errors per API path prefix (e.g. 'rent', 'check/ord-1', 'cancel/ord-1')."""

    def __init__(self) -> None:
        self.routes: dict[str, deque[Any]] = {}
        self.calls: list[tuple[str, dict[str, str]]] = []

    def queue(self, route_key: str, *items: Any) -> None:
        q = self.routes.setdefault(route_key, deque())
        q.extend(items)

    def __call__(self, req: Any, timeout: int = 20, context: Any = None) -> FakeHTTPResponse:
        parsed = urllib.parse.urlparse(req.full_url)
        path = parsed.path.split("/api/v1/", 1)[-1]
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        self.calls.append((path, qs))
        q = self.routes.get(path)
        if not q:
            raise AssertionError(f"Unexpected HTTP call: {path} params={qs}")
        item = q.popleft()
        if isinstance(item, Exception):
            raise item
        return FakeHTTPResponse(item)


class TestHupSMSClientFaultTolerance(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp.name)
        self.clock = FakeClock()
        self.router = MockRouter()
        self.blacklist = PhoneBlacklist(
            path=self.tmp_dir / "used_phones.json",
            default_ttl_seconds=3600.0,
            time_fn=self.clock.time,
        )
        self.logger = OtpOrderLogger(path=self.tmp_dir / "otp_orders.jsonl")
        mock_token = "-".join(("unit", "mock", "val", "999"))
        self.mock_token = mock_token
        self.client = HupSMSClient(
            api_key=mock_token,
            base_url="https://hupsms.com",
            http_max_retries=2,
            http_backoff_base=0.5,
            http_backoff_max=4.0,
            sleep_fn=self.clock.sleep,
            monotonic_fn=self.clock.monotonic,
            time_fn=self.clock.time,
            opener=self.router,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _read_logs(self) -> list[dict[str, Any]]:
        log_path = self.tmp_dir / "otp_orders.jsonl"
        if not log_path.exists():
            return []
        return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # Scenario 1: Receive OTP successfully on first phone
    def test_01_receive_otp_success(self) -> None:
        self.router.queue(
            "rent",
            {"status": "success", "data": {"orderId": "ord-1", "phone": "0912345678", "price": 1500, "balance": 10000}},
        )
        self.router.queue(
            "check/ord-1",
            {"status": "success", "data": {"orderId": "ord-1", "phone": "0912345678", "status": "pending", "otp": None}},
            {"status": "success", "data": {"orderId": "ord-1", "phone": "0912345678", "status": "success", "otp": "482910"}},
        )
        submitted: list[str] = []

        result = acquire_otp_with_retry(
            self.client,
            service_id=180205,
            submit_phone=lambda o: (submitted.append(o.phone), "OK")[1],
            otp_timeout_seconds=180,
            poll_interval_seconds=4,
            max_phone_retries=5,
            blacklist=self.blacklist,
            order_logger=self.logger,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.state, OtpFlowState.SUCCESS)
        self.assertEqual(result.otp, "482910")
        self.assertEqual(submitted, ["0912345678"])
        self.assertEqual(result.total_refund, 0)
        self.assertEqual(result.balance_after, 10000)
        logs = self._read_logs()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["result"], "success")
        self.assertEqual(logs[0]["orderId"], "ord-1")
        self.assertNotIn(self.mock_token, json.dumps(logs))

    # Scenario 2: 180s timeout -> cancel & refund -> rent second phone -> success
    def test_02_timeout_180s_cancel_refund_then_retry_success(self) -> None:
        self.router.queue(
            "rent",
            {"status": "success", "data": {"orderId": "ord-t1", "phone": "0900000001", "price": 1500, "balance": 8500}},
            {"status": "success", "data": {"orderId": "ord-t2", "phone": "0900000002", "price": 1500, "balance": 8500}},
        )
        # 46 polls (initial + 45*4s=180s) + 1 final check on timeout = 47 pending responses
        pending_payload = {"status": "success", "data": {"orderId": "ord-t1", "phone": "0900000001", "status": "pending", "otp": None}}
        self.router.queue("check/ord-t1", *([pending_payload] * 47))
        self.router.queue("cancel/ord-t1", {"status": "success", "data": {"refund": 1500}})
        self.router.queue(
            "check/ord-t2",
            {"status": "success", "data": {"orderId": "ord-t2", "phone": "0900000002", "status": "success", "otp": "778899"}},
        )

        result = self.client.acquire_otp_with_retry(
            service_id=180205,
            otp_timeout_seconds=180,
            poll_interval_seconds=4,
            max_phone_retries=5,
            blacklist=self.blacklist,
            order_logger=self.logger,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.otp, "778899")
        self.assertEqual(result.total_refund, 1500)
        self.assertEqual(len(result.attempts), 2)
        self.assertEqual(result.attempts[0].result, "otp_timeout")
        self.assertEqual(result.attempts[0].refund_amount, 1500)
        self.assertEqual(result.attempts[0].balance_after, 10000)
        self.assertGreaterEqual(result.attempts[0].wait_seconds, 180.0)
        self.assertEqual(result.attempts[1].result, "success")

    # Scenario 3: Race condition OTP_ALREADY_RECEIVED while cancelling at timeout
    def test_03_race_condition_otp_already_received_on_cancel(self) -> None:
        self.router.queue(
            "rent",
            {"status": "success", "data": {"orderId": "ord-race", "phone": "0911111111", "price": 1500, "balance": 5000}},
        )
        # 2 polls at 4s intervals cover 8s timeout + 1 final check still pending
        pending = {"status": "success", "data": {"orderId": "ord-race", "phone": "0911111111", "status": "pending", "otp": None}}
        self.router.queue(
            "check/ord-race",
            pending,
            pending,
            pending,
            pending,  # final check before cancel
            {"status": "success", "data": {"orderId": "ord-race", "phone": "0911111111", "status": "success", "smsContent": "Ma xac minh VBAP cua ban la 654321"}},
        )
        self.router.queue(
            "cancel/ord-race",
            {"status": "error", "code": "OTP_ALREADY_RECEIVED", "message": "OTP already arrived"},
        )

        result = self.client.acquire_otp_with_retry(
            service_id=180205,
            otp_timeout_seconds=8,
            poll_interval_seconds=4,
            max_phone_retries=3,
            order_logger=self.logger,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.state, OtpFlowState.SUCCESS)
        self.assertEqual(result.otp, "654321")
        self.assertEqual(result.total_refund, 0)
        logs = self._read_logs()
        self.assertEqual(logs[0]["result"], "success_rescued_on_cancel")
        self.assertEqual(logs[0]["cancel_status"], "otp_already_received")

    # Scenario 4: Phone already registered -> immediate cancel + blacklist -> rent new phone -> success
    def test_04_phone_already_exists_cancels_blacklists_and_retries(self) -> None:
        self.router.queue(
            "rent",
            {"status": "success", "data": {"orderId": "ord-dup", "phone": "0922222222", "price": 1500, "balance": 8500}},
            {"status": "success", "data": {"orderId": "ord-ok", "phone": "0933333333", "price": 1500, "balance": 8500}},
        )
        self.router.queue("cancel/ord-dup", {"status": "success", "data": {"refund": 1500}})
        self.router.queue(
            "check/ord-ok",
            {"status": "success", "data": {"orderId": "ord-ok", "phone": "0933333333", "status": "success", "otp": "112233"}},
        )

        def submit_cb(order: Any) -> str:
            if order.phone == "0922222222":
                raise PhoneAlreadyRegisteredError("Số điện thoại đã được đăng ký")
            return "OK"

        result = self.client.acquire_otp_with_retry(
            service_id=180205,
            submit_phone=submit_cb,
            otp_timeout_seconds=180,
            poll_interval_seconds=4,
            max_phone_retries=5,
            blacklist=self.blacklist,
            order_logger=self.logger,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.otp, "112233")
        self.assertEqual(result.total_refund, 1500)
        # Ensure we NEVER called /check for the duplicate phone!
        check_calls = [p for p, _ in self.router.calls if p == "check/ord-dup"]
        self.assertEqual(check_calls, [])
        # Blacklist stores normalized number (works with +84 / 84 / 0 formats)
        self.assertTrue(self.blacklist.is_blacklisted("+84922222222"))
        self.assertTrue(self.blacklist.is_blacklisted("0922222222"))

    # Scenario 5: Pool returns a phone already in blacklist -> auto cancel & skip without submitting
    def test_05_blacklisted_phone_auto_skipped_before_submit(self) -> None:
        self.blacklist.add("84944444444", reason="phone_already_exists", order_id="old-ord", service_id=180205)
        self.router.queue(
            "rent",
            {"status": "success", "data": {"orderId": "ord-bl", "phone": "0944444444", "price": 1500, "balance": 8500}},
            {"status": "success", "data": {"orderId": "ord-fresh", "phone": "0955555555", "price": 1500, "balance": 8500}},
        )
        self.router.queue("cancel/ord-bl", {"status": "success", "data": {"refund": 1500}})
        self.router.queue(
            "check/ord-fresh",
            {"status": "success", "data": {"orderId": "ord-fresh", "phone": "0955555555", "status": "success", "otp": "334455"}},
        )
        submitted: list[str] = []

        result = self.client.acquire_otp_with_retry(
            service_id=180205,
            submit_phone=lambda o: (submitted.append(o.phone), "PHONE_ALREADY_EXISTS" if o.phone == "0944444444" else "OK")[1],
            otp_timeout_seconds=180,
            poll_interval_seconds=4,
            max_phone_retries=5,
            blacklist=self.blacklist,
            order_logger=self.logger,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.otp, "334455")
        self.assertEqual(submitted, ["0955555555"])
        self.assertEqual(result.attempts[0].result, "blacklisted_phone")
        self.assertEqual(result.attempts[0].refund_amount, 1500)

    # Scenario 6: INSUFFICIENT_BALANCE stops immediately without retrying
    def test_06_insufficient_balance_stops_immediately(self) -> None:
        self.router.queue(
            "rent",
            {"status": "error", "code": "INSUFFICIENT_BALANCE", "message": "Số dư không đủ"},
        )

        result = self.client.acquire_otp_with_retry(
            service_id=180205,
            max_phone_retries=5,
            order_logger=self.logger,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.state, OtpFlowState.FAILED)
        self.assertEqual(result.error_code, "INSUFFICIENT_BALANCE")
        self.assertEqual(len([p for p, _ in self.router.calls if p == "rent"]), 1)

    # Bonus A: Fallback serviceId switch after consecutive timeouts + CANCEL_NOT_SUPPORTED safety
    def test_07_fallback_service_switch_and_cancel_not_supported(self) -> None:
        self.router.queue(
            "rent",
            {"status": "success", "data": {"orderId": "ord-s1", "phone": "0966666661", "price": 1500, "balance": 8000, "expiration": self.clock.time() + 4}},
            {"status": "success", "data": {"orderId": "ord-s2", "phone": "0966666662", "price": 1500, "balance": 6500, "expiration": self.clock.time() + 8}},
            {"status": "success", "data": {"orderId": "ord-s3", "phone": "0966666663", "price": 1800, "balance": 4700}},
        )
        pending1 = {"status": "success", "data": {"orderId": "ord-s1", "phone": "0966666661", "status": "pending", "otp": None}}
        pending2 = {"status": "success", "data": {"orderId": "ord-s2", "phone": "0966666662", "status": "pending", "otp": None}}
        self.router.queue("check/ord-s1", pending1, pending1, pending1)
        self.router.queue("cancel/ord-s1", {"status": "error", "code": "CANCEL_NOT_SUPPORTED", "message": "Cannot cancel"})
        self.router.queue("check/ord-s2", pending2, pending2, pending2)
        self.router.queue("cancel/ord-s2", {"status": "error", "code": "ORDER_EXPIRED", "message": "Expired"})
        self.router.queue(
            "check/ord-s3",
            {"status": "success", "data": {"orderId": "ord-s3", "phone": "0966666663", "status": "success", "otp": "990011"}},
        )

        result = self.client.acquire_otp_with_retry(
            service_id=180205,
            fallback_service_ids=(180206,),
            timeout_switch_threshold=2,
            otp_timeout_seconds=180,
            poll_interval_seconds=4,
            max_phone_retries=5,
            order_logger=self.logger,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.service_id, 180206)
        self.assertEqual(result.otp, "990011")
        rent_sids = [qs["serviceId"] for p, qs in self.router.calls if p == "rent"]
        self.assertEqual(rent_sids, ["180205", "180205", "180206"])
        self.assertEqual(result.attempts[0].cancel_status, "cancel_not_supported")
        self.assertEqual(result.attempts[1].cancel_status, "order_expired")

    # Bonus B: RATE_LIMIT (429 Retry-After) & HTTP 503 backoff recovery + secret masking
    def test_08_rate_limit_and_5xx_backoff_recovery_and_secret_masking(self) -> None:
        self.router.queue(
            "balance",
            make_http_error(429, {"status": "error", "code": "RATE_LIMIT", "message": "Too many requests"}, retry_after="2"),
            make_http_error(503, raw_body=f"Service Unavailable api_key={self.mock_token}"),
            {"status": "success", "data": {"balance": 12345}},
        )

        bal = self.client.get_balance()
        self.assertEqual(bal, 12345)
        self.assertGreaterEqual(len(self.clock.sleeps), 2)
        self.assertEqual(self.clock.sleeps[0], 2.0)

        # Verify secret masking on unrecoverable error
        self.router.queue(
            "balance",
            make_http_error(400, {"status": "error", "code": "INVALID_PARAMETERS", "message": f"Bad url ?api_key={self.mock_token}"}),
        )
        with self.assertRaises(HupSMSError) as ctx:
            self.client.get_balance()
        self.assertEqual(ctx.exception.code, "INVALID_PARAMETERS")
        self.assertNotIn(self.mock_token, str(ctx.exception))

    # Bonus C: Min-cancel-age delay retry + SERVICE_NOT_FOUND immediate stop
    def test_09_min_cancel_age_retry_and_service_not_found(self) -> None:
        self.router.queue(
            "cancel/ord-min",
            {"status": "error", "code": "API_ERROR", "message": "Chưa đủ thời gian tối thiểu, vui lòng thử lại sau 3 giây"},
            {"status": "success", "data": {"refund": 1500}},
        )
        c_res = self.client.cancel_order_safe("ord-min")
        self.assertEqual(c_res.outcome, "cancelled")
        self.assertEqual(c_res.refund, 1500)
        self.assertIn(3.0, self.clock.sleeps)

        self.router.queue(
            "rent",
            {"status": "error", "code": "SERVICE_NOT_FOUND", "message": "Service not found"},
        )
        res = self.client.acquire_otp_with_retry(service_id=999999, max_phone_retries=5)
        self.assertFalse(res.success)
        self.assertEqual(res.error_code, "SERVICE_NOT_FOUND")
        self.assertEqual(len([p for p, _ in self.router.calls if p == "rent"]), 1)

    # Bonus D: Blacklist TTL expiry and phone normalization
    def test_10_blacklist_ttl_and_normalization(self) -> None:
        self.assertEqual(normalize_phone("+84 912-345-678"), "0912345678")
        self.blacklist.add("84988888888", ttl_seconds=10.0)
        self.assertTrue(self.blacklist.is_blacklisted("0988888888"))
        self.clock.sleep(11.0)
        self.assertFalse(self.blacklist.is_blacklisted("0988888888"))
        # Confirm persistence reloaded from disk works cleanly
        self.blacklist.add("0977777777", ttl_seconds=0.0)
        reloaded = PhoneBlacklist(path=self.tmp_dir / "used_phones.json", time_fn=self.clock.time)
        self.assertTrue(reloaded.is_blacklisted("+84977777777"))

    # Bonus E: Callback returning "PHONE_ALREADY_EXISTS" string works identically to raising exception
    def test_11_callback_string_phone_already_exists_and_max_retries_limit(self) -> None:
        self.router.queue(
            "rent",
            {"status": "success", "data": {"orderId": "ord-r1", "phone": "0910000001", "price": 1500, "balance": 5000}},
            {"status": "success", "data": {"orderId": "ord-r2", "phone": "0910000002", "price": 1500, "balance": 5000}},
        )
        self.router.queue("cancel/ord-r1", {"status": "success", "data": {"refund": 1500}})
        self.router.queue("cancel/ord-r2", {"status": "success", "data": {"refund": 1500}})

        res = self.client.acquire_otp_with_retry(
            service_id=180205,
            submit_phone=lambda _o: "PHONE_ALREADY_EXISTS",
            max_phone_retries=2,
            blacklist=self.blacklist,
            order_logger=self.logger,
        )

        self.assertFalse(res.success)
        self.assertEqual(res.error_code, "MAX_PHONE_RETRIES_EXCEEDED")
        self.assertEqual(res.total_refund, 3000)
        self.assertEqual(len(res.attempts), 2)

    # Scenario 12: Exact Vietnamese toast 'Kho hết số, vui lòng thử lại sau' switches fallback without burning max_phone_retries
    def test_12_out_of_stock_vietnamese_toast_switches_fallback(self) -> None:
        self.router.queue(
            "rent",
            {"status": "error", "code": "API_ERROR", "message": "Kho hết số, vui lòng thử lại sau"},
            {"status": "success", "data": {"orderId": "ord-fb34", "phone": "0981111111", "price": 2800, "balance": 104700}},
        )
        self.router.queue(
            "check/ord-fb34",
            {"status": "success", "data": {"orderId": "ord-fb34", "phone": "0981111111", "status": "success", "otp": "556677"}},
        )

        res = self.client.acquire_otp_with_retry(
            service_id=180205,
            fallback_service_ids=(34,),
            max_phone_retries=1,  # Proves out-of-stock did NOT burn attempt #1!
            no_number_wait_seconds=15.0,
            no_number_max_retries=5,
            order_logger=self.logger,
        )

        self.assertTrue(res.success)
        self.assertEqual(res.service_id, 34)
        self.assertEqual(res.otp, "556677")
        rent_sids = [qs["serviceId"] for p, qs in self.router.calls if p == "rent"]
        self.assertEqual(rent_sids, ["180205", "34"])

    # Scenario 13: All services out of stock -> polite escalating cooldown (anti-spam) then clean stop
    def test_13_out_of_stock_polite_cooldown_and_stop(self) -> None:
        oos = {"status": "error", "code": "NO_NUMBER_AVAILABLE", "message": "Kho hết số, vui lòng thử lại sau"}
        # 2 services * (1 initial round + 2 waited rounds) = 6 responses
        self.router.queue("rent", oos, oos, oos, oos, oos, oos)
        states: list[OtpFlowState] = []

        res = self.client.acquire_otp_with_retry(
            service_id=180205,
            fallback_service_ids=(34,),
            max_phone_retries=5,
            no_number_wait_seconds=15.0,
            no_number_max_wait_seconds=60.0,
            no_number_max_retries=2,
            on_state=lambda st, _m: states.append(st),
            order_logger=self.logger,
        )

        self.assertFalse(res.success)
        self.assertEqual(res.error_code, "NO_NUMBER_AVAILABLE")
        self.assertEqual(states.count(OtpFlowState.WAITING_STOCK), 2)
        self.assertIn(15.0, self.clock.sleeps)
        self.assertIn(22.5, self.clock.sleeps)

    # Scenario 14: WAIT_OTP is strictly passive — ZERO resend triggers or UI actions across full 180s window
    def test_14_wait_otp_is_strictly_passive_zero_resend_for_full_180s(self) -> None:
        from mumu_controller import MuMuController

        # Structural guarantee: resend enum, callback params, and tap_resend helper are completely eradicated
        self.assertFalse(hasattr(OtpFlowState, "RESEND" + "_OTP"))
        self.assertFalse(hasattr(MuMuController, "tap_resend_otp_if_available"))

        self.router.queue(
            "rent",
            {"status": "success", "data": {"orderId": "ord-passive", "phone": "0982222222", "price": 2500, "balance": 105000}},
        )
        pending = {"status": "success", "data": {"orderId": "ord-passive", "phone": "0982222222", "status": "pending", "otp": None}}
        # 46 pending checks (180s @ 4s/poll) + final timeout check -> clean cancel & refund with zero resend
        self.router.queue("check/ord-passive", *([pending] * 47))
        self.router.queue("cancel/ord-passive", {"status": "success", "data": {"refund": 2500}})

        seen_states: list[OtpFlowState] = []
        submit_calls: list[str] = []

        res = self.client.acquire_otp_with_retry(
            service_id=180205,
            submit_phone=lambda o: (submit_calls.append(o.phone), "OK")[1],
            otp_timeout_seconds=180,
            poll_interval_seconds=4,
            max_phone_retries=1,
            on_state=lambda st, _m: seen_states.append(st),
            order_logger=self.logger,
        )

        self.assertFalse(res.success)
        self.assertEqual(submit_calls, ["0982222222"])  # Exactly 1 submit for this rented phone!
        self.assertEqual(res.total_refund, 2500)
        self.assertIn(OtpFlowState.WAIT_OTP, seen_states)
        self.assertIn(OtpFlowState.OTP_TIMEOUT, seen_states)
        self.assertTrue(all("RESEND" not in s.value for s in seen_states))

    # Scenario 15: After 180s timeout, cooldown + before_rent_retry recovery runs BEFORE renting phone #2; abort saves money if recovery fails
    def test_15_timeout_cooldown_and_before_rent_retry_recovery(self) -> None:
        self.router.queue(
            "rent",
            {"status": "success", "data": {"orderId": "ord-c1", "phone": "0983333331", "price": 2500, "balance": 105000}},
            {"status": "success", "data": {"orderId": "ord-c2", "phone": "0983333332", "price": 2500, "balance": 105000}},
        )
        pending = {"status": "success", "data": {"orderId": "ord-c1", "phone": "0983333331", "status": "pending", "otp": None}}
        self.router.queue("check/ord-c1", *([pending] * 47))
        self.router.queue("cancel/ord-c1", {"status": "success", "data": {"refund": 2500}})
        self.router.queue(
            "check/ord-c2",
            {"status": "success", "data": {"orderId": "ord-c2", "phone": "0983333332", "status": "success", "otp": "246810"}},
        )
        recover_events: list[tuple[int, OtpFlowState]] = []

        res = self.client.acquire_otp_with_retry(
            service_id=180205,
            otp_timeout_seconds=180,
            poll_interval_seconds=4,
            timeout_retry_cooldown_seconds=5.0,
            before_rent_retry=lambda att, reason: recover_events.append((att, reason)),
            order_logger=self.logger,
        )

        self.assertTrue(res.success)
        self.assertEqual(res.otp, "246810")
        self.assertEqual(recover_events, [(2, OtpFlowState.OTP_TIMEOUT)])
        self.assertIn(5.0, self.clock.sleeps)

        # Verify failed recovery aborts BEFORE calling /rent a second time (saves balance!)
        self.router.calls.clear()
        self.router.queue(
            "rent",
            {"status": "success", "data": {"orderId": "ord-fail", "phone": "0984444444", "price": 2500, "balance": 102500}},
        )
        self.router.queue("check/ord-fail", {"status": "success", "data": {"orderId": "ord-fail", "phone": "0984444444", "status": "pending", "otp": None}}, {"status": "success", "data": {"orderId": "ord-fail", "phone": "0984444444", "status": "pending", "otp": None}})
        self.router.queue("cancel/ord-fail", {"status": "success", "data": {"refund": 2500}})

        def _broken_recover(_att: int, _reason: OtpFlowState) -> None:
            raise RuntimeError("Cannot return to RegisterScreen")

        res_fail = self.client.acquire_otp_with_retry(
            service_id=180205,
            otp_timeout_seconds=0,
            poll_interval_seconds=4,
            timeout_retry_cooldown_seconds=0.0,
            before_rent_retry=_broken_recover,
        )
        self.assertFalse(res_fail.success)
        self.assertEqual(res_fail.error_code, "RETRY_RECOVERY_FAILED")
        self.assertEqual(len([p for p, _ in self.router.calls if p == "rent"]), 1)

    # Scenario 16: Default no_number_max_retries=0 waits indefinitely (>10 times!) until stock returns
    def test_16_out_of_stock_unlimited_waits_past_10_until_stock_returns(self) -> None:
        oos = {"status": "error", "code": "NO_NUMBER_AVAILABLE", "message": "Kho hết số, vui lòng thử lại sau"}
        self.router.queue(
            "rent",
            *([oos] * 15),
            {"status": "success", "data": {"orderId": "ord-inf", "phone": "0985555555", "price": 1200, "balance": 101300}},
        )
        self.router.queue(
            "check/ord-inf",
            {"status": "success", "data": {"orderId": "ord-inf", "phone": "0985555555", "status": "success", "otp": "778899"}},
        )
        wait_msgs: list[str] = []

        res = self.client.acquire_otp_with_retry(
            service_id=180205,
            max_phone_retries=1,  # Proves unlimited stock waits never burn phone retry budget
            no_number_wait_seconds=15.0,
            no_number_max_wait_seconds=60.0,
            # Default no_number_max_retries=0 -> unlimited!
            on_state=lambda st, m: wait_msgs.append(m) if st == OtpFlowState.WAITING_STOCK else None,
            order_logger=self.logger,
        )

        self.assertTrue(res.success)
        self.assertEqual(res.otp, "778899")
        self.assertEqual(len(wait_msgs), 15)
        self.assertIn("lần 15/∞", wait_msgs[-1])
        self.assertEqual(max(self.clock.sleeps), 60.0)

    # Scenario 17: Unlimited out-of-stock wait still stops immediately when stop_check triggers
    def test_17_out_of_stock_unlimited_stops_cleanly_on_stop_check(self) -> None:
        oos = {"status": "error", "code": "NO_NUMBER_AVAILABLE", "message": "Kho hết số"}
        self.router.queue("rent", *([oos] * 20))
        waits = 0

        def _on_state(st: OtpFlowState, _m: str) -> None:
            nonlocal waits
            if st == OtpFlowState.WAITING_STOCK:
                waits += 1

        res = self.client.acquire_otp_with_retry(
            service_id=180205,
            no_number_wait_seconds=15.0,
            no_number_max_retries=0,
            stop_check=lambda: waits >= 12,
            on_state=_on_state,
        )

        self.assertFalse(res.success)
        self.assertEqual(res.state, OtpFlowState.STOPPED)
        self.assertEqual(waits, 12)


if __name__ == "__main__":
    unittest.main()

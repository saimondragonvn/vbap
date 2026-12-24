"""Fault-tolerant HupSMS API v1 client with state-machine retry, blacklist, and reconciliation logs.

Standard library only (Python 3.11+, zero external pip dependencies).
"""

from __future__ import annotations

import json
import os
import random
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Sequence

FATAL_API_CODES = frozenset(
    {
        "INSUFFICIENT_BALANCE",
        "SERVICE_NOT_FOUND",
        "INVALID_PARAMETERS",
        "MISSING_API_KEY",
        "INVALID_API_KEY",
        "UNAUTHORIZED",
    }
)

TRANSIENT_API_CODES = frozenset(
    {
        "RATE_LIMIT",
        "NETWORK_ERROR",
        "TIMEOUT",
        "HTTP_429",
        "HTTP_500",
        "HTTP_502",
        "HTTP_503",
        "HTTP_504",
    }
)

TERMINAL_ORDER_STATUSES = frozenset({"success", "cancelled", "expired"})

NO_NUMBER_CODES = frozenset(
    {
        "NO_NUMBER_AVAILABLE",
        "OUT_OF_STOCK",
        "NO_STOCK",
        "EMPTY_STOCK",
    }
)

_NO_NUMBER_MESSAGE_HINTS = (
    "kho hết số",
    "kho het so",
    "hết số",
    "het so",
    "không có số",
    "khong co so",
    "tạm hết",
    "tam het",
    "no number",
    "out of stock",
    "no phone",
)


def is_no_number_error(code: str, message: str = "") -> bool:
    """Detect HupSMS out-of-stock responses across both error codes and localized toast messages."""
    norm_code = str(code or "").strip().upper()
    if norm_code in NO_NUMBER_CODES:
        return True
    low_msg = str(message or "").lower()
    return any(hint in low_msg for hint in _NO_NUMBER_MESSAGE_HINTS)


_MIN_CANCEL_AGE_HINTS = (
    "chưa đủ thời gian",
    "chua du thoi gian",
    "tối thiểu",
    "toi thieu",
    "too early",
    "minimum",
    "wait",
    "please try again after",
)

_API_KEY_QUERY_RE = re.compile(r"(api_key=)[^&\s]+", re.IGNORECASE)
_OTP_FALLBACK_RE = re.compile(r"\b(\d{4,8})\b")
_SECONDS_HINT_RE = re.compile(r"(\d{1,3})\s*(?:s|sec|second|seconds|giây|giay)\b", re.IGNORECASE)


def _sanitize_secret(text: str, api_key: str = "") -> str:
    cleaned = _API_KEY_QUERY_RE.sub(r"\1***", str(text))
    if api_key:
        cleaned = cleaned.replace(api_key, "***")
    return cleaned


def normalize_phone(phone: str) -> str:
    """Normalize Vietnamese phone numbers so +84/84/0 prefixes match identically."""
    digits = re.sub(r"\D+", "", str(phone or ""))
    if digits.startswith("84") and len(digits) >= 11:
        digits = "0" + digits[2:]
    return digits


def parse_expiration_epoch(value: Any) -> float | None:
    """Parse API `data.expiration` (epoch seconds, epoch ms, or ISO-8601) into Unix epoch seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts <= 0:
            return None
        return ts / 1000.0 if ts > 1_000_000_000_000 else ts
    raw = str(value).strip()
    if not raw:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        ts = float(raw)
        if ts <= 0:
            return None
        return ts / 1000.0 if ts > 1_000_000_000_000 else ts
    try:
        iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    raw = header_value.strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        return max(0.0, float(raw))
    return None


def _extract_wait_seconds_hint(message: str) -> float | None:
    match = _SECONDS_HINT_RE.search(message or "")
    if match:
        return max(1.0, min(15.0, float(match.group(1))))
    return None


def _is_min_cancel_delay_error(message: str) -> bool:
    low = (message or "").lower()
    return any(hint in low for hint in _MIN_CANCEL_AGE_HINTS)


class HupSMSError(RuntimeError):
    """Raised when HupSMS API returns an error or network failure."""

    def __init__(
        self,
        message: str,
        code: str = "API_ERROR",
        http_status: int = 0,
        retry_after: float | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.retry_after = retry_after

    @property
    def is_fatal(self) -> bool:
        return self.code in FATAL_API_CODES

    @property
    def is_transient(self) -> bool:
        return self.code in TRANSIENT_API_CODES or 500 <= self.http_status <= 599 or self.http_status == 429


    @property
    def is_no_number(self) -> bool:
        return is_no_number_error(self.code, str(self))


class PhoneAlreadyRegisteredError(RuntimeError):
    """Raised by submit_phone callback when target system reports the number already exists."""


class OtpFlowState(str, Enum):
    """Finite states for a single OTP acquisition session."""

    RENT_NUMBER = "RENT_NUMBER"
    WAITING_STOCK = "WAITING_STOCK"
    CHECK_BLACKLIST = "CHECK_BLACKLIST"
    SUBMIT_PHONE = "SUBMIT_PHONE"
    WAIT_OTP = "WAIT_OTP"
    RESEND_OTP = "RESEND_OTP"
    PHONE_ALREADY_EXISTS = "PHONE_ALREADY_EXISTS"
    OTP_TIMEOUT = "OTP_TIMEOUT"
    ORDER_EXPIRED = "ORDER_EXPIRED"
    CANCEL_ORDER = "CANCEL_ORDER"
    SWITCH_SERVICE = "SWITCH_SERVICE"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    STOPPED = "STOPPED"


@dataclass(frozen=True)
class OTPService:
    id: int
    name: str
    server: str
    price: int
    timeout_minutes: int

    @property
    def label(self) -> str:
        return f"[{self.server}] {self.name} — {self.price:,}đ (ID: {self.id})"


@dataclass(frozen=True)
class RentOrder:
    order_id: str
    phone: str
    price: int
    expiration: int | float | str | None
    balance: int | None
    service_id: int | None = None


@dataclass(frozen=True)
class OrderStatus:
    order_id: str
    phone: str
    status: str  # pending | success | cancelled | expired
    otp: str | None
    sms_content: str | None
    expiration: int | float | str | None
    is_voice_otp: bool = False
    audio_url: str | None = None


@dataclass(frozen=True)
class CancelResult:
    order_id: str
    outcome: str  # cancelled | otp_already_received | cancel_not_supported | order_expired | order_not_pending | failed
    refund: int = 0
    rescued_status: OrderStatus | None = None
    code: str = "OK"
    message: str = ""


@dataclass(frozen=True)
class OtpAttemptRecord:
    attempt: int
    order_id: str
    phone: str
    service_id: int
    result: str
    wait_seconds: float
    refund_amount: int
    balance_after: int | None
    cancel_status: str
    detail: str = ""

    def to_log_dict(self) -> dict[str, Any]:
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "orderId": self.order_id,
            "phone": self.phone,
            "serviceId": self.service_id,
            "result": self.result,
            "wait_seconds": round(self.wait_seconds, 2),
            "refund_amount": int(self.refund_amount),
            "balance_after": self.balance_after,
            "cancel_status": self.cancel_status,
            "attempt": self.attempt,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class OtpAcquisitionResult:
    success: bool
    state: OtpFlowState
    order: RentOrder | None
    status: OrderStatus | None
    otp: str | None
    service_id: int
    attempts: tuple[OtpAttemptRecord, ...]
    total_refund: int
    balance_after: int | None
    message: str
    error_code: str = ""


class PhoneBlacklist:
    """Thread-safe persistent JSON blacklist for already-registered phones with optional TTL."""

    def __init__(
        self,
        path: str | Path = "data/used_phones.json",
        default_ttl_seconds: float = 604800.0,
        time_fn: Callable[[], float] = time.time,
    ):
        self.path = Path(path)
        self.default_ttl_seconds = max(0.0, float(default_ttl_seconds))
        self._time_fn = time_fn
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._load_unlocked()

    def _load_unlocked(self) -> None:
        if not self.path.exists():
            self._entries = {}
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._entries = {}
            return
        if not isinstance(raw, dict):
            self._entries = {}
            return
        cleaned: dict[str, dict[str, Any]] = {}
        for phone_key, meta in raw.items():
            norm = normalize_phone(phone_key)
            if norm and isinstance(meta, dict):
                cleaned[norm] = meta
        self._entries = cleaned
        self._prune_expired_unlocked(self._time_fn())

    def _prune_expired_unlocked(self, now: float) -> bool:
        expired_keys = [
            key
            for key, meta in self._entries.items()
            if meta.get("expires_at") is not None and float(meta["expires_at"]) <= now
        ]
        for key in expired_keys:
            self._entries.pop(key, None)
        return bool(expired_keys)

    def _save_unlocked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        payload = json.dumps(self._entries, ensure_ascii=False, indent=2, sort_keys=True)
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.path)

    def is_blacklisted(self, phone: str) -> bool:
        norm = normalize_phone(phone)
        if not norm:
            return False
        with self._lock:
            changed = self._prune_expired_unlocked(self._time_fn())
            if changed:
                self._save_unlocked()
            return norm in self._entries

    def add(
        self,
        phone: str,
        *,
        reason: str = "phone_already_exists",
        order_id: str = "",
        service_id: int | None = None,
        ttl_seconds: float | None = None,
    ) -> None:
        norm = normalize_phone(phone)
        if not norm:
            return
        now = self._time_fn()
        ttl = self.default_ttl_seconds if ttl_seconds is None else max(0.0, float(ttl_seconds))
        expires_at = (now + ttl) if ttl > 0 else None
        with self._lock:
            self._prune_expired_unlocked(now)
            self._entries[norm] = {
                "reason": reason,
                "order_id": order_id,
                "service_id": service_id,
                "added_at": now,
                "expires_at": expires_at,
            }
            self._save_unlocked()

    def remove(self, phone: str) -> bool:
        norm = normalize_phone(phone)
        if not norm:
            return False
        with self._lock:
            existed = self._entries.pop(norm, None) is not None
            if existed:
                self._save_unlocked()
            return existed

    def list_active(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            changed = self._prune_expired_unlocked(self._time_fn())
            if changed:
                self._save_unlocked()
            return {k: dict(v) for k, v in self._entries.items()}


class OtpOrderLogger:
    """Thread-safe JSONL logger recording every finalized OTP order for reconciliation."""

    def __init__(self, path: str | Path = "logs/otp_orders.jsonl"):
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(self, attempt: OtpAttemptRecord, api_key: str = "") -> dict[str, Any]:
        entry = attempt.to_log_dict()
        entry["detail"] = _sanitize_secret(entry.get("detail", ""), api_key)
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return entry


class HupSMSClient:
    """Fault-tolerant HTTP client for https://hupsms.com/api/v1."""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://hupsms.com",
        timeout: int = 20,
        *,
        http_max_retries: int = 3,
        http_backoff_base: float = 1.0,
        http_backoff_max: float = 12.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
        time_fn: Callable[[], float] = time.time,
        opener: Callable[..., Any] | None = None,
    ):
        if not api_key:
            raise HupSMSError(
                "Thiếu HUPSMS_API_KEY trong file .env",
                code="MISSING_API_KEY",
            )
        self._api_key = api_key
        self.api_base = f"{base_url.rstrip('/')}/api/v1"
        self.timeout = timeout
        self.http_max_retries = max(0, int(http_max_retries))
        self.http_backoff_base = max(0.0, float(http_backoff_base))
        self.http_backoff_max = max(0.0, float(http_backoff_max))
        self._sleep_fn = sleep_fn
        self._monotonic_fn = monotonic_fn
        self._time_fn = time_fn
        self._opener = opener
        self._ssl_ctx = ssl.create_default_context()

    def _compute_backoff(self, attempt_idx: int, retry_after: float | None = None) -> float:
        if retry_after is not None and retry_after > 0:
            return min(self.http_backoff_max, retry_after) if self.http_backoff_max > 0 else 0.0
        if self.http_backoff_base <= 0:
            return 0.0
        exp = min(self.http_backoff_max, self.http_backoff_base * (2 ** attempt_idx))
        jitter = random.uniform(0.0, min(0.5, exp * 0.2))
        return min(self.http_backoff_max, exp + jitter)

    def _interruptible_sleep(self, seconds: float, stop_check: Callable[[], bool] | None = None) -> bool:
        """Sleep up to `seconds`; returns True if interrupted by stop_check."""
        if seconds <= 0:
            return bool(stop_check and stop_check())
        if stop_check is None or self._sleep_fn is not time.sleep:
            if stop_check and stop_check():
                return True
            self._sleep_fn(seconds)
            return bool(stop_check and stop_check())
        end = self._monotonic_fn() + seconds
        while True:
            if stop_check():
                return True
            remaining = end - self._monotonic_fn()
            if remaining <= 0:
                return False
            self._sleep_fn(min(0.25, remaining))

    def _open_url(self, req: urllib.request.Request) -> Any:
        if self._opener is not None:
            return self._opener(req, timeout=self.timeout, context=self._ssl_ctx)
        return urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_ctx)

    def _get_once(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        query: dict[str, Any] = {"api_key": self._api_key}
        if params:
            for key, value in params.items():
                if value is not None and str(value).strip() != "":
                    query[key] = str(value).strip()

        url = f"{self.api_base}/{path.lstrip('/')}?{urllib.parse.urlencode(query)}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "VBAP-HupSMS-Tool/2.0",
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with self._open_url(req) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                payload = json.loads(raw)
        except urllib.error.HTTPError as exc:
            retry_after = _parse_retry_after(exc.headers.get("Retry-After") if exc.headers else None)
            body_text = ""
            try:
                body_text = exc.read().decode("utf-8", errors="replace")
                err_json = json.loads(body_text)
                msg = _sanitize_secret(err_json.get("message") or f"HTTP {exc.code}", self._api_key)
                code = str(err_json.get("code") or f"HTTP_{exc.code}").strip()
                raise HupSMSError(msg, code=code, http_status=exc.code, retry_after=retry_after) from exc
            except HupSMSError:
                raise
            except Exception:
                safe_body = _sanitize_secret(body_text[:200], self._api_key)
                raise HupSMSError(
                    f"Lỗi HTTP {exc.code}: {safe_body}",
                    code="RATE_LIMIT" if exc.code == 429 else f"HTTP_{exc.code}",
                    http_status=exc.code,
                    retry_after=retry_after,
                ) from exc
        except (TimeoutError, urllib.error.URLError) as exc:
            reason = getattr(exc, "reason", exc)
            is_timeout = isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError) or "timed out" in str(reason).lower()
            code = "TIMEOUT" if is_timeout else "NETWORK_ERROR"
            safe_reason = _sanitize_secret(str(reason), self._api_key)
            raise HupSMSError(f"Không thể kết nối tới HupSMS: {safe_reason}", code=code) from exc
        except json.JSONDecodeError as exc:
            raise HupSMSError("Phản hồi JSON từ HupSMS không hợp lệ", code="INVALID_JSON") from exc

        if not isinstance(payload, dict):
            raise HupSMSError("Cấu trúc JSON từ HupSMS không hợp lệ", code="INVALID_JSON")

        if payload.get("status") != "success":
            msg = _sanitize_secret(payload.get("message") or "Yêu cầu HupSMS thất bại", self._api_key)
            code = str(payload.get("code") or "API_ERROR").strip()
            raise HupSMSError(msg, code=code)
        return payload

    def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        max_retries: int | None = None,
        stop_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        retries = self.http_max_retries if max_retries is None else max(0, int(max_retries))
        attempt = 0
        while True:
            try:
                return self._get_once(path, params=params)
            except HupSMSError as exc:
                if (not exc.is_transient) or attempt >= retries:
                    raise
                delay = self._compute_backoff(attempt, retry_after=exc.retry_after)
                if self._interruptible_sleep(delay, stop_check):
                    raise
                attempt += 1

    def get_balance(self) -> int:
        payload = self._get("balance")
        return int((payload.get("data") or {}).get("balance", 0))

    def get_services(self, server: int | None = None) -> list[OTPService]:
        params = {"server": server} if server is not None else None
        payload = self._get("services", params=params)
        items = payload.get("data") or []
        return [
            OTPService(
                id=int(item["id"]),
                name=str(item.get("name", "")),
                server=str(item.get("server", "")),
                price=int(item.get("price", 0)),
                timeout_minutes=int(item.get("timeoutMinutes", 10)),
            )
            for item in items
        ]

    def find_services(self, keyword: str = "", server: int | None = None) -> list[OTPService]:
        services = self.get_services(server=server)
        if not keyword.strip():
            return sorted(services, key=lambda s: (s.price, s.name.lower()))
        kw = keyword.strip().lower()
        matched = [s for s in services if kw in s.name.lower() or kw in s.server.lower()]
        return sorted(matched, key=lambda s: (s.price, s.name.lower()))

    def rent_number(
        self,
        service_id: int,
        network: str | None = None,
        prefix: str | None = None,
    ) -> RentOrder:
        params: dict[str, Any] = {"serviceId": service_id}
        if network:
            params["network"] = network
        if prefix:
            params["prefix"] = prefix
        payload = self._get("rent", params=params)
        data = payload.get("data") or {}
        raw_balance = data.get("balance")
        return RentOrder(
            order_id=str(data.get("orderId", "")),
            phone=str(data.get("phone", "")),
            price=int(data.get("price", 0)),
            expiration=data.get("expiration"),
            balance=int(raw_balance) if raw_balance is not None else None,
            service_id=service_id,
        )

    def check_order(self, order_id: str, *, max_retries: int | None = None) -> OrderStatus:
        safe_id = urllib.parse.quote(str(order_id), safe="")
        payload = self._get(f"check/{safe_id}", max_retries=max_retries)
        data = payload.get("data") or {}
        raw_otp = data.get("otp")
        sms_content = data.get("smsContent")
        if (not raw_otp) and sms_content:
            match = _OTP_FALLBACK_RE.search(str(sms_content))
            if match:
                raw_otp = match.group(1)
        return OrderStatus(
            order_id=str(data.get("orderId", order_id)),
            phone=str(data.get("phone", "")),
            status=str(data.get("status", "pending")).strip().lower(),
            otp=str(raw_otp).strip() if raw_otp else None,
            sms_content=sms_content,
            expiration=data.get("expiration"),
            is_voice_otp=bool(data.get("is_voice_otp", False)),
            audio_url=data.get("audio_url"),
        )

    def cancel_order(self, order_id: str) -> int:
        """Cancel an order and return refund amount; raises HupSMSError on API rejection."""
        safe_id = urllib.parse.quote(str(order_id), safe="")
        payload = self._get(f"cancel/{safe_id}")
        return int((payload.get("data") or {}).get("refund", 0))

    def _rescue_otp_status(self, order_id: str, retries: int = 2) -> OrderStatus | None:
        last_status: OrderStatus | None = None
        for idx in range(max(1, retries)):
            try:
                last_status = self.check_order(order_id, max_retries=1)
                if last_status.otp or last_status.status == "success":
                    return last_status
            except HupSMSError:
                pass
            if idx + 1 < retries:
                self._sleep_fn(min(0.5, self.http_backoff_base) if self.http_backoff_base > 0 else 0.0)
        return last_status

    def cancel_order_safe(
        self,
        order_id: str,
        *,
        max_retries: int = 3,
        stop_check: Callable[[], bool] | None = None,
    ) -> CancelResult:
        """Fault-tolerant cancel handler covering OTP_ALREADY_RECEIVED, expiry, and min-cancel-age."""
        safe_id = urllib.parse.quote(str(order_id), safe="")
        attempt = 0
        while True:
            try:
                payload = self._get(f"cancel/{safe_id}", max_retries=0, stop_check=stop_check)
                refund = int((payload.get("data") or {}).get("refund", 0))
                return CancelResult(
                    order_id=order_id,
                    outcome="cancelled",
                    refund=refund,
                    code="OK",
                    message=f"Đã hủy đơn {order_id}, hoàn {refund:,}đ",
                )
            except HupSMSError as exc:
                code = exc.code
                msg = str(exc)

                if code == "OTP_ALREADY_RECEIVED":
                    rescued = self._rescue_otp_status(order_id, retries=2)
                    return CancelResult(
                        order_id=order_id,
                        outcome="otp_already_received",
                        refund=0,
                        rescued_status=rescued,
                        code=code,
                        message="OTP đã về ngay lúc hủy — lấy lại mã từ /check",
                    )

                if code == "CANCEL_NOT_SUPPORTED":
                    return CancelResult(
                        order_id=order_id,
                        outcome="cancel_not_supported",
                        refund=0,
                        code=code,
                        message="Nhà cung cấp không hỗ trợ hủy — chờ hết hạn để tự hoàn tiền",
                    )

                if code == "ORDER_EXPIRED":
                    return CancelResult(
                        order_id=order_id,
                        outcome="order_expired",
                        refund=0,
                        code=code,
                        message="Đơn đã hết hạn — hệ thống sẽ tự hoàn tiền",
                    )

                if code == "ORDER_NOT_PENDING":
                    rescued = self._rescue_otp_status(order_id, retries=1)
                    return CancelResult(
                        order_id=order_id,
                        outcome="order_not_pending",
                        refund=0,
                        rescued_status=rescued,
                        code=code,
                        message=f"Đơn không còn ở trạng thái pending ({rescued.status if rescued else 'unknown'})",
                    )

                should_retry_delay = exc.is_transient or _is_min_cancel_delay_error(msg)
                if should_retry_delay and attempt < max_retries:
                    hint = _extract_wait_seconds_hint(msg) if _is_min_cancel_delay_error(msg) else None
                    delay = hint if hint is not None else self._compute_backoff(attempt, retry_after=exc.retry_after)
                    if not self._interruptible_sleep(delay, stop_check):
                        attempt += 1
                        continue

                return CancelResult(
                    order_id=order_id,
                    outcome="failed",
                    refund=0,
                    code=code,
                    message=msg,
                )

    def rerent_number(self, phone: str) -> RentOrder:
        payload = self._get("rerent", params={"phone": phone})
        data = payload.get("data") or {}
        raw_balance = data.get("balance")
        return RentOrder(
            order_id=str(data.get("orderId", "")),
            phone=str(data.get("phone", phone)),
            price=int(data.get("price", 0)),
            expiration=data.get("expiration"),
            balance=int(raw_balance) if raw_balance is not None else None,
        )

    def wait_for_otp(
        self,
        order_id: str,
        poll_interval: float = 4.0,
        max_wait_seconds: float = 180.0,
        stop_check: Callable[[], bool] | None = None,
        on_poll: Callable[[OrderStatus, int], None] | None = None,
        *,
        expiration: int | float | str | None = None,
        final_check_on_timeout: bool = True,
        resend_after_seconds: float = 0.0,
        max_resends: int = 0,
        on_resend: Callable[[int], bool] | None = None,
    ) -> OrderStatus:
        """Poll /check/{orderId} tracking monotonic timeout, API data.expiration, and optional resend."""
        poll_interval = max(0.0, float(poll_interval))
        started_mono = self._monotonic_fn()
        deadline_mono = started_mono + max(0.0, float(max_wait_seconds))
        exp_epoch = parse_expiration_epoch(expiration)
        resend_interval = max(0.0, float(resend_after_seconds))
        resend_limit = max(0, int(max_resends)) if (on_resend is not None and resend_interval > 0) else 0
        resend_count = 0
        next_resend_at = (started_mono + resend_interval) if resend_limit > 0 else float("inf")
        attempt = 0
        consecutive_transient = 0
        last_status = OrderStatus(
            order_id=order_id,
            phone="",
            status="pending",
            otp=None,
            sms_content=None,
            expiration=expiration,
        )

        def _remaining_seconds() -> float:
            rem = deadline_mono - self._monotonic_fn()
            if exp_epoch is not None:
                rem = min(rem, exp_epoch - self._time_fn())
            return rem

        while True:
            if stop_check and stop_check():
                return last_status

            attempt += 1
            try:
                last_status = self.check_order(order_id, max_retries=1)
                consecutive_transient = 0
                parsed_status_exp = parse_expiration_epoch(last_status.expiration)
                if parsed_status_exp is not None:
                    exp_epoch = parsed_status_exp if exp_epoch is None else min(exp_epoch, parsed_status_exp)
                if on_poll:
                    on_poll(last_status, attempt)
                if last_status.status in TERMINAL_ORDER_STATUSES or last_status.otp:
                    return last_status
            except HupSMSError as exc:
                if not exc.is_transient or exc.is_fatal:
                    raise
                consecutive_transient += 1
                if _remaining_seconds() <= 0 or consecutive_transient > self.http_max_retries + 2:
                    return last_status
                backoff = self._compute_backoff(min(consecutive_transient - 1, 3), retry_after=exc.retry_after)
                if self._interruptible_sleep(min(backoff, max(0.0, _remaining_seconds())), stop_check):
                    return last_status
                continue

            # Trigger free mid-wait OTP resend (e.g. tap 'Gửi lại mã' at 65s) while order is still pending
            remaining = _remaining_seconds()
            if (
                on_resend is not None
                and resend_count < resend_limit
                and remaining > poll_interval
                and self._monotonic_fn() >= next_resend_at
            ):
                resend_count += 1
                next_resend_at = self._monotonic_fn() + resend_interval
                try:
                    on_resend(resend_count)
                except Exception:
                    pass

            remaining = _remaining_seconds()
            if remaining <= 0:
                if final_check_on_timeout and not (stop_check and stop_check()):
                    try:
                        final_status = self.check_order(order_id, max_retries=1)
                        last_status = final_status
                        if on_poll:
                            on_poll(final_status, attempt + 1)
                    except HupSMSError:
                        pass
                return last_status

            sleep_for = min(poll_interval, remaining)
            if self._interruptible_sleep(sleep_for, stop_check):
                return last_status

    def acquire_otp_with_retry(
        self,
        service_id: int,
        submit_phone: Callable[[RentOrder], str | None] | None = None,
        *,
        network: str | None = None,
        prefix: str | None = None,
        otp_timeout_seconds: float = 180.0,
        poll_interval_seconds: float = 4.0,
        max_phone_retries: int = 5,
        fallback_service_ids: Sequence[int] = (),
        timeout_switch_threshold: int = 2,
        blacklist: PhoneBlacklist | None = None,
        blacklist_ttl_seconds: float | None = None,
        order_logger: OtpOrderLogger | None = None,
        stop_check: Callable[[], bool] | None = None,
        on_state: Callable[[OtpFlowState, str], None] | None = None,
        on_poll: Callable[[OrderStatus, int], None] | None = None,
        on_rent: Callable[[RentOrder, int], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        rent_lock: threading.Lock | None = None,
        rent_stagger_seconds: float = 0.0,
        cancel_on_stop: bool = False,
        no_number_wait_seconds: float = 15.0,
        no_number_max_wait_seconds: float = 60.0,
        no_number_max_retries: int = 0,  # <= 0: unlimited wait until stock returns or stop_check triggers
        timeout_retry_cooldown_seconds: float = 5.0,
        otp_resend_after_seconds: float = 0.0,
        otp_max_resends: int = 0,
        on_resend_otp: Callable[[RentOrder, int], bool] | None = None,
        before_rent_retry: Callable[[int, OtpFlowState], None] | None = None,
    ) -> OtpAcquisitionResult:
        """Execute full OTP acquisition state machine with stock waits, resend, recovery, and fallback."""
        service_chain: list[int] = [int(service_id)]
        for fid in fallback_service_ids:
            fid_int = int(fid)
            if fid_int > 0 and fid_int not in service_chain:
                service_chain.append(fid_int)

        max_attempts = max(1, int(max_phone_retries))
        switch_threshold = max(1, int(timeout_switch_threshold))
        base_stock_wait = max(0.0, float(no_number_wait_seconds))
        max_stock_wait = max(base_stock_wait, float(no_number_max_wait_seconds))
        max_stock_retries = max(0, int(no_number_max_retries))
        timeout_cooldown = max(0.0, float(timeout_retry_cooldown_seconds))

        service_idx = 0
        consecutive_timeouts = 0
        stock_waits = 0
        stock_round_misses = 0
        total_refund = 0
        last_balance: int | None = None
        last_retry_reason: OtpFlowState | None = None
        attempts: list[OtpAttemptRecord] = []

        def _emit_state(state: OtpFlowState, msg: str) -> None:
            if on_state:
                on_state(state, msg)
            if on_log:
                on_log(f"[{state.value}] {msg}")

        def _record(
            *,
            attempt: int,
            order_id: str,
            phone: str,
            active_service_id: int,
            result: str,
            wait_seconds: float,
            refund_amount: int,
            balance_after: int | None,
            cancel_status: str,
            detail: str = "",
        ) -> None:
            rec = OtpAttemptRecord(
                attempt=attempt,
                order_id=order_id,
                phone=phone,
                service_id=active_service_id,
                result=result,
                wait_seconds=wait_seconds,
                refund_amount=refund_amount,
                balance_after=balance_after,
                cancel_status=cancel_status,
                detail=detail,
            )
            attempts.append(rec)
            if len(attempts) > 500:
                del attempts[:100]
            if order_logger is not None:
                order_logger.record(rec, api_key=self._api_key)

        def _advance_service(reason: str, *, wrap: bool = False) -> bool:
            nonlocal service_idx, consecutive_timeouts
            if len(service_chain) <= 1:
                return False
            if not wrap and service_idx + 1 >= len(service_chain):
                return False
            old_sid = service_chain[service_idx]
            service_idx = (service_idx + 1) % len(service_chain) if wrap else (service_idx + 1)
            consecutive_timeouts = 0
            new_sid = service_chain[service_idx]
            _emit_state(
                OtpFlowState.SWITCH_SERVICE,
                f"Chuyển serviceId {old_sid} -> {new_sid} ({reason})",
            )
            return True

        def _stopped_result() -> OtpAcquisitionResult:
            _emit_state(OtpFlowState.STOPPED, "Đã dừng theo yêu cầu")
            return OtpAcquisitionResult(
                success=False,
                state=OtpFlowState.STOPPED,
                order=None,
                status=None,
                otp=None,
                service_id=service_chain[service_idx],
                attempts=tuple(attempts),
                total_refund=total_refund,
                balance_after=last_balance,
                message="Đã dừng phiên lấy OTP",
            )

        attempt = 1
        while attempt <= max_attempts:
            if stop_check and stop_check():
                return _stopped_result()

            # Recover target screen (e.g. Back off OTP screen -> RegisterScreen) BEFORE spending money renting again
            if last_retry_reason is not None and before_rent_retry is not None:
                try:
                    before_rent_retry(attempt, last_retry_reason)
                except Exception as exc:
                    _emit_state(OtpFlowState.FAILED, f"Không khôi phục được màn hình trước khi thuê số mới: {exc}")
                    return OtpAcquisitionResult(
                        success=False,
                        state=OtpFlowState.FAILED,
                        order=None,
                        status=None,
                        otp=None,
                        service_id=service_chain[service_idx],
                        attempts=tuple(attempts),
                        total_refund=total_refund,
                        balance_after=last_balance,
                        message=str(exc),
                        error_code="RETRY_RECOVERY_FAILED",
                    )
                last_retry_reason = None

            active_sid = service_chain[service_idx]
            _emit_state(
                OtpFlowState.RENT_NUMBER,
                f"Thuê số lần {attempt}/{max_attempts} (serviceId={active_sid})",
            )
            attempt_started = self._monotonic_fn()

            try:
                lock_ctx: AbstractContextManager[Any] = rent_lock if rent_lock is not None else nullcontext()
                with lock_ctx:
                    order = self.rent_number(active_sid, network=network, prefix=prefix)
                    if rent_stagger_seconds > 0:
                        self._interruptible_sleep(rent_stagger_seconds, stop_check)
            except HupSMSError as exc:
                waited = max(0.0, self._monotonic_fn() - attempt_started)
                if exc.code in ("INSUFFICIENT_BALANCE", "SERVICE_NOT_FOUND") or exc.is_fatal:
                    result_tag = exc.code.lower()
                    _record(
                        attempt=attempt,
                        order_id="",
                        phone="",
                        active_service_id=active_sid,
                        result=result_tag,
                        wait_seconds=waited,
                        refund_amount=0,
                        balance_after=last_balance,
                        cancel_status="not_needed",
                        detail=str(exc),
                    )
                    _emit_state(OtpFlowState.FAILED, f"Dừng ngay do lỗi [{exc.code}]: {exc}")
                    return OtpAcquisitionResult(
                        success=False,
                        state=OtpFlowState.FAILED,
                        order=None,
                        status=None,
                        otp=None,
                        service_id=active_sid,
                        attempts=tuple(attempts),
                        total_refund=total_refund,
                        balance_after=last_balance,
                        message=str(exc),
                        error_code=exc.code,
                    )

                # Separate anti-spam stock-wait budget so 'Kho hết số' doesn't burn max_phone_retries
                if exc.is_no_number:
                    stock_round_misses += 1
                    _record(
                        attempt=attempt,
                        order_id="",
                        phone="",
                        active_service_id=active_sid,
                        result="no_number_available",
                        wait_seconds=waited,
                        refund_amount=0,
                        balance_after=last_balance,
                        cancel_status="not_needed",
                        detail=str(exc),
                    )
                    if len(service_chain) > 1 and stock_round_misses < len(service_chain):
                        _advance_service("Kho hết số", wrap=True)
                        continue

                    stock_round_misses = 0
                    if max_stock_retries > 0 and stock_waits >= max_stock_retries:
                        exhaust_msg = (
                            f"Kho hết số trên toàn bộ service {service_chain} "
                            f"sau {stock_waits} lần chờ (đạt giới hạn no_number_max_retries={max_stock_retries})."
                        )
                        _emit_state(OtpFlowState.FAILED, exhaust_msg)
                        return OtpAcquisitionResult(
                            success=False,
                            state=OtpFlowState.FAILED,
                            order=None,
                            status=None,
                            otp=None,
                            service_id=active_sid,
                            attempts=tuple(attempts),
                            total_refund=total_refund,
                            balance_after=last_balance,
                            message=exhaust_msg,
                            error_code="NO_NUMBER_AVAILABLE",
                        )

                    stock_waits += 1
                    wait_s = min(max_stock_wait, base_stock_wait * (1.5 ** min(stock_waits - 1, 20)))
                    limit_label = (
                        f"{stock_waits}/{max_stock_retries}"
                        if max_stock_retries > 0
                        else f"lần {stock_waits}/∞"
                    )
                    _emit_state(
                        OtpFlowState.WAITING_STOCK,
                        f"Kho hết số (serviceId={active_sid}) — chờ {wait_s:.0f}s rồi thử lại ({limit_label})",
                    )
                    if self._interruptible_sleep(wait_s, stop_check):
                        return _stopped_result()
                    if len(service_chain) > 1:
                        _advance_service("Hết 1 vòng chờ kho", wrap=True)
                    continue

                _record(
                    attempt=attempt,
                    order_id="",
                    phone="",
                    active_service_id=active_sid,
                    result="error",
                    wait_seconds=waited,
                    refund_amount=0,
                    balance_after=last_balance,
                    cancel_status="not_needed",
                    detail=f"[{exc.code}] {exc}",
                )
                if attempt >= max_attempts:
                    _emit_state(OtpFlowState.FAILED, f"Hết lượt thử thuê số: {exc}")
                    return OtpAcquisitionResult(
                        success=False,
                        state=OtpFlowState.FAILED,
                        order=None,
                        status=None,
                        otp=None,
                        service_id=active_sid,
                        attempts=tuple(attempts),
                        total_refund=total_refund,
                        balance_after=last_balance,
                        message=str(exc),
                        error_code=exc.code,
                    )
                attempt += 1
                continue

            stock_waits = 0
            stock_round_misses = 0
            if order.balance is not None:
                last_balance = order.balance
            if on_rent:
                on_rent(order, attempt)

            # Check local blacklist BEFORE submitting phone to target system
            if blacklist is not None and blacklist.is_blacklisted(order.phone):
                _emit_state(
                    OtpFlowState.CHECK_BLACKLIST,
                    f"Số {order.phone} nằm trong blacklist — hủy đơn {order.order_id} và đổi số",
                )
                cancel_res = self.cancel_order_safe(order.order_id, stop_check=stop_check)
                total_refund += cancel_res.refund
                if order.balance is not None and cancel_res.refund > 0:
                    last_balance = order.balance + cancel_res.refund
                _record(
                    attempt=attempt,
                    order_id=order.order_id,
                    phone=order.phone,
                    active_service_id=active_sid,
                    result="blacklisted_phone",
                    wait_seconds=max(0.0, self._monotonic_fn() - attempt_started),
                    refund_amount=cancel_res.refund,
                    balance_after=last_balance,
                    cancel_status=cancel_res.outcome,
                    detail=cancel_res.message,
                )
                attempt += 1
                continue

            # Submit phone to target application / registration form
            if submit_phone is not None:
                _emit_state(
                    OtpFlowState.SUBMIT_PHONE,
                    f"Gửi số {order.phone} (đơn {order.order_id})",
                )
                phone_exists_reason = ""
                try:
                    submit_ret = submit_phone(order)
                    if isinstance(submit_ret, str) and submit_ret.strip().upper() == "PHONE_ALREADY_EXISTS":
                        phone_exists_reason = "callback returned PHONE_ALREADY_EXISTS"
                except PhoneAlreadyRegisteredError as exc:
                    phone_exists_reason = str(exc) or "Số điện thoại đã được đăng ký"
                except Exception as exc:
                    cancel_res = self.cancel_order_safe(order.order_id, stop_check=stop_check)
                    total_refund += cancel_res.refund
                    if order.balance is not None and cancel_res.refund > 0:
                        last_balance = order.balance + cancel_res.refund
                    _record(
                        attempt=attempt,
                        order_id=order.order_id,
                        phone=order.phone,
                        active_service_id=active_sid,
                        result="submit_failed",
                        wait_seconds=max(0.0, self._monotonic_fn() - attempt_started),
                        refund_amount=cancel_res.refund,
                        balance_after=last_balance,
                        cancel_status=cancel_res.outcome,
                        detail=f"{type(exc).__name__}: {exc}",
                    )
                    _emit_state(OtpFlowState.FAILED, f"Lỗi khi nhập số điện thoại: {exc}")
                    raise

                if phone_exists_reason:
                    _emit_state(
                        OtpFlowState.PHONE_ALREADY_EXISTS,
                        f"Số {order.phone} đã có tài khoản — hủy ngay & lưu blacklist",
                    )
                    cancel_res = self.cancel_order_safe(order.order_id, stop_check=stop_check)
                    total_refund += cancel_res.refund
                    if order.balance is not None and cancel_res.refund > 0:
                        last_balance = order.balance + cancel_res.refund
                    if blacklist is not None:
                        blacklist.add(
                            order.phone,
                            reason="phone_already_exists",
                            order_id=order.order_id,
                            service_id=active_sid,
                            ttl_seconds=blacklist_ttl_seconds,
                        )
                    _record(
                        attempt=attempt,
                        order_id=order.order_id,
                        phone=order.phone,
                        active_service_id=active_sid,
                        result="phone_already_exists",
                        wait_seconds=max(0.0, self._monotonic_fn() - attempt_started),
                        refund_amount=cancel_res.refund,
                        balance_after=last_balance,
                        cancel_status=cancel_res.outcome,
                        detail=f"{phone_exists_reason} | {cancel_res.message}",
                    )
                    last_retry_reason = OtpFlowState.PHONE_ALREADY_EXISTS
                    attempt += 1
                    continue

            # Poll for OTP tracking OTP_TIMEOUT_SECONDS, API expiration, and optional free resend
            _emit_state(
                OtpFlowState.WAIT_OTP,
                f"Chờ OTP cho {order.phone} (tối đa {int(otp_timeout_seconds)}s, poll {poll_interval_seconds}s)",
            )
            poll_started = self._monotonic_fn()

            def _handle_resend(resend_idx: int) -> bool:
                assert on_resend_otp is not None
                _emit_state(
                    OtpFlowState.RESEND_OTP,
                    f"Chưa thấy OTP — thử bấm gửi lại mã trên app (lần {resend_idx}/{otp_max_resends})",
                )
                return bool(on_resend_otp(order, resend_idx))

            try:
                status = self.wait_for_otp(
                    order_id=order.order_id,
                    poll_interval=poll_interval_seconds,
                    max_wait_seconds=otp_timeout_seconds,
                    stop_check=stop_check,
                    on_poll=on_poll,
                    expiration=order.expiration,
                    final_check_on_timeout=True,
                    resend_after_seconds=otp_resend_after_seconds,
                    max_resends=otp_max_resends,
                    on_resend=_handle_resend if on_resend_otp is not None else None,
                )
            except HupSMSError as exc:
                waited = max(0.0, self._monotonic_fn() - poll_started)
                _record(
                    attempt=attempt,
                    order_id=order.order_id,
                    phone=order.phone,
                    active_service_id=active_sid,
                    result="error",
                    wait_seconds=waited,
                    refund_amount=0,
                    balance_after=last_balance,
                    cancel_status="not_needed",
                    detail=f"[{exc.code}] {exc}",
                )
                if exc.is_fatal:
                    _emit_state(OtpFlowState.FAILED, f"Dừng ngay do lỗi [{exc.code}]: {exc}")
                    return OtpAcquisitionResult(
                        success=False,
                        state=OtpFlowState.FAILED,
                        order=order,
                        status=None,
                        otp=None,
                        service_id=active_sid,
                        attempts=tuple(attempts),
                        total_refund=total_refund,
                        balance_after=last_balance,
                        message=str(exc),
                        error_code=exc.code,
                    )
                attempt += 1
                continue

            waited = max(0.0, self._monotonic_fn() - poll_started)

            if stop_check and stop_check() and not status.otp:
                cancel_outcome = "not_needed"
                refund_amt = 0
                if cancel_on_stop and status.status == "pending":
                    c_res = self.cancel_order_safe(order.order_id)
                    cancel_outcome = c_res.outcome
                    refund_amt = c_res.refund
                    total_refund += refund_amt
                    if order.balance is not None and refund_amt > 0:
                        last_balance = order.balance + refund_amt
                _record(
                    attempt=attempt,
                    order_id=order.order_id,
                    phone=order.phone,
                    active_service_id=active_sid,
                    result="stopped",
                    wait_seconds=waited,
                    refund_amount=refund_amt,
                    balance_after=last_balance,
                    cancel_status=cancel_outcome,
                    detail="Stopped by caller",
                )
                _emit_state(OtpFlowState.STOPPED, "Đã dừng chờ OTP")
                return OtpAcquisitionResult(
                    success=False,
                    state=OtpFlowState.STOPPED,
                    order=order,
                    status=status,
                    otp=None,
                    service_id=active_sid,
                    attempts=tuple(attempts),
                    total_refund=total_refund,
                    balance_after=last_balance,
                    message="Đã dừng chờ OTP",
                )

            if status.otp:
                _record(
                    attempt=attempt,
                    order_id=order.order_id,
                    phone=order.phone,
                    active_service_id=active_sid,
                    result="success",
                    wait_seconds=waited,
                    refund_amount=0,
                    balance_after=last_balance,
                    cancel_status="not_needed",
                    detail="OTP received",
                )
                _emit_state(OtpFlowState.SUCCESS, f"Nhận OTP thành công cho {order.phone} sau {waited:.1f}s")
                return OtpAcquisitionResult(
                    success=True,
                    state=OtpFlowState.SUCCESS,
                    order=order,
                    status=status,
                    otp=status.otp,
                    service_id=active_sid,
                    attempts=tuple(attempts),
                    total_refund=total_refund,
                    balance_after=last_balance,
                    message="Nhận OTP thành công",
                )

            if status.status == "expired":
                consecutive_timeouts += 1
                _emit_state(
                    OtpFlowState.ORDER_EXPIRED,
                    f"Đơn {order.order_id} hết hạn (chờ tự hoàn tiền) — timeout liên tiếp {consecutive_timeouts}",
                )
                _record(
                    attempt=attempt,
                    order_id=order.order_id,
                    phone=order.phone,
                    active_service_id=active_sid,
                    result="order_expired",
                    wait_seconds=waited,
                    refund_amount=0,
                    balance_after=last_balance,
                    cancel_status="order_expired",
                    detail="API returned expired status",
                )
                if consecutive_timeouts >= switch_threshold:
                    _advance_service(f"{consecutive_timeouts} lần hết hạn liên tiếp")
                last_retry_reason = OtpFlowState.ORDER_EXPIRED
                attempt += 1
                if attempt <= max_attempts and timeout_cooldown > 0:
                    if self._interruptible_sleep(timeout_cooldown, stop_check):
                        return _stopped_result()
                continue

            if status.status == "cancelled":
                consecutive_timeouts += 1
                _record(
                    attempt=attempt,
                    order_id=order.order_id,
                    phone=order.phone,
                    active_service_id=active_sid,
                    result="order_cancelled",
                    wait_seconds=waited,
                    refund_amount=0,
                    balance_after=last_balance,
                    cancel_status="cancelled",
                    detail="Order cancelled externally",
                )
                last_retry_reason = OtpFlowState.OTP_TIMEOUT
                attempt += 1
                continue

            # Timeout while still pending -> safe cancel (handles OTP_ALREADY_RECEIVED race!)
            _emit_state(
                OtpFlowState.OTP_TIMEOUT,
                f"Quá {int(otp_timeout_seconds)}s không thấy OTP — tiến hành hủy đơn {order.order_id}",
            )
            _emit_state(OtpFlowState.CANCEL_ORDER, f"Gọi hủy an toàn đơn {order.order_id}")
            cancel_res = self.cancel_order_safe(order.order_id, stop_check=stop_check)

            # Rescue OTP if it arrived right while cancelling
            if cancel_res.rescued_status and cancel_res.rescued_status.otp:
                rescued = cancel_res.rescued_status
                _record(
                    attempt=attempt,
                    order_id=order.order_id,
                    phone=order.phone,
                    active_service_id=active_sid,
                    result="success_rescued_on_cancel",
                    wait_seconds=waited,
                    refund_amount=0,
                    balance_after=last_balance,
                    cancel_status=cancel_res.outcome,
                    detail=cancel_res.message,
                )
                _emit_state(
                    OtpFlowState.SUCCESS,
                    f"Cứu được OTP về sát giờ hủy cho {order.phone} ({cancel_res.code})",
                )
                return OtpAcquisitionResult(
                    success=True,
                    state=OtpFlowState.SUCCESS,
                    order=order,
                    status=rescued,
                    otp=rescued.otp,
                    service_id=active_sid,
                    attempts=tuple(attempts),
                    total_refund=total_refund,
                    balance_after=last_balance,
                    message="Nhận OTP sát giờ hủy",
                )

            total_refund += cancel_res.refund
            if order.balance is not None and cancel_res.refund > 0:
                last_balance = order.balance + cancel_res.refund
            consecutive_timeouts += 1
            _record(
                attempt=attempt,
                order_id=order.order_id,
                phone=order.phone,
                active_service_id=active_sid,
                result="otp_timeout",
                wait_seconds=waited,
                refund_amount=cancel_res.refund,
                balance_after=last_balance,
                cancel_status=cancel_res.outcome,
                detail=cancel_res.message,
            )
            if consecutive_timeouts >= switch_threshold:
                _advance_service(f"{consecutive_timeouts} lần timeout liên tiếp")
            last_retry_reason = OtpFlowState.OTP_TIMEOUT
            attempt += 1
            if attempt <= max_attempts and timeout_cooldown > 0:
                if self._interruptible_sleep(timeout_cooldown, stop_check):
                    return _stopped_result()

        final_msg = f"Đã vượt quá giới hạn {max_attempts} lần thử thuê số mà chưa lấy được OTP."
        _emit_state(OtpFlowState.FAILED, final_msg)
        return OtpAcquisitionResult(
            success=False,
            state=OtpFlowState.FAILED,
            order=None,
            status=None,
            otp=None,
            service_id=service_chain[service_idx],
            attempts=tuple(attempts),
            total_refund=total_refund,
            balance_after=last_balance,
            message=final_msg,
            error_code="MAX_PHONE_RETRIES_EXCEEDED",
        )


def acquire_otp_with_retry(
    client: HupSMSClient,
    service_id: int,
    submit_phone: Callable[[RentOrder], str | None] | None = None,
    **kwargs: Any,
) -> OtpAcquisitionResult:
    """Module-level convenience wrapper around `HupSMSClient.acquire_otp_with_retry`."""
    return client.acquire_otp_with_retry(service_id=service_id, submit_phone=submit_phone, **kwargs)

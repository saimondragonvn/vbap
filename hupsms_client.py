"""HupSMS API v1 client (standard library only, zero external pip deps)."""

from __future__ import annotations

import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable


class HupSMSError(RuntimeError):
    """Raised when HupSMS API returns an error or network failure."""

    def __init__(self, message: str, code: str = "API_ERROR", http_status: int = 0):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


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
    expiration: int | None
    balance: int | None


@dataclass(frozen=True)
class OrderStatus:
    order_id: str
    phone: str
    status: str  # pending | success | cancelled | expired
    otp: str | None
    sms_content: str | None
    expiration: int | None
    is_voice_otp: bool = False
    audio_url: str | None = None


class HupSMSClient:
    """Client for https://hupsms.com/api/v1 endpoints."""

    def __init__(self, api_key: str, base_url: str = "https://hupsms.com", timeout: int = 20):
        if not api_key:
            raise HupSMSError(
                "Thiếu HUPSMS_API_KEY trong file .env",
                code="MISSING_API_KEY",
            )
        self._api_key = api_key
        self.api_base = f"{base_url.rstrip('/')}/api/v1"
        self.timeout = timeout
        self._ssl_ctx = ssl.create_default_context()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        query: dict[str, Any] = {"api_key": self._api_key}
        if params:
            for k, v in params.items():
                if v is not None and str(v).strip() != "":
                    query[k] = str(v).strip()

        url = f"{self.api_base}/{path.lstrip('/')}?{urllib.parse.urlencode(query)}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "VBAP-HupSMS-Tool/1.0",
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_ctx) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                payload = json.loads(raw)
        except urllib.error.HTTPError as exc:
            body_text = ""
            try:
                body_text = exc.read().decode("utf-8", errors="replace")
                err_json = json.loads(body_text)
                msg = err_json.get("message") or f"HTTP {exc.code}"
                code = err_json.get("code") or f"HTTP_{exc.code}"
                raise HupSMSError(msg, code=code, http_status=exc.code) from exc
            except HupSMSError:
                raise
            except Exception:
                raise HupSMSError(
                    f"Lỗi HTTP {exc.code}: {body_text[:200]}",
                    code=f"HTTP_{exc.code}",
                    http_status=exc.code,
                ) from exc
        except urllib.error.URLError as exc:
            raise HupSMSError(f"Không thể kết nối tới HupSMS: {exc.reason}", code="NETWORK_ERROR") from exc
        except json.JSONDecodeError as exc:
            raise HupSMSError("Phản hồi JSON từ HupSMS không hợp lệ", code="INVALID_JSON") from exc

        if payload.get("status") != "success":
            raise HupSMSError(
                payload.get("message") or "Yêu cầu HupSMS thất bại",
                code=payload.get("code") or "API_ERROR",
            )
        return payload

    def get_balance(self) -> int:
        payload = self._get("balance")
        return int(payload.get("data", {}).get("balance", 0))

    def get_services(self, server: int | None = None) -> list[OTPService]:
        params = {"server": server} if server is not None else None
        payload = self._get("services", params=params)
        items = payload.get("data") or []
        services = [
            OTPService(
                id=int(item["id"]),
                name=str(item.get("name", "")),
                server=str(item.get("server", "")),
                price=int(item.get("price", 0)),
                timeout_minutes=int(item.get("timeoutMinutes", 10)),
            )
            for item in items
        ]
        return services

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
        return RentOrder(
            order_id=str(data.get("orderId", "")),
            phone=str(data.get("phone", "")),
            price=int(data.get("price", 0)),
            expiration=data.get("expiration"),
            balance=data.get("balance"),
        )

    def check_order(self, order_id: str) -> OrderStatus:
        safe_id = urllib.parse.quote(str(order_id), safe="")
        payload = self._get(f"check/{safe_id}")
        data = payload.get("data") or {}
        raw_otp = data.get("otp")
        sms_content = data.get("smsContent")
        # Fallback: extract 4-8 digit OTP from smsContent if API left otp empty
        if (not raw_otp) and sms_content:
            m = re.search(r"\b(\d{4,8})\b", str(sms_content))
            if m:
                raw_otp = m.group(1)
        return OrderStatus(
            order_id=str(data.get("orderId", order_id)),
            phone=str(data.get("phone", "")),
            status=str(data.get("status", "pending")),
            otp=str(raw_otp).strip() if raw_otp else None,
            sms_content=sms_content,
            expiration=data.get("expiration"),
            is_voice_otp=bool(data.get("is_voice_otp", False)),
            audio_url=data.get("audio_url"),
        )

    def cancel_order(self, order_id: str) -> int:
        safe_id = urllib.parse.quote(str(order_id), safe="")
        payload = self._get(f"cancel/{safe_id}")
        return int(payload.get("data", {}).get("refund", 0))

    def rerent_number(self, phone: str) -> RentOrder:
        payload = self._get("rerent", params={"phone": phone})
        data = payload.get("data") or {}
        return RentOrder(
            order_id=str(data.get("orderId", "")),
            phone=str(data.get("phone", phone)),
            price=int(data.get("price", 0)),
            expiration=data.get("expiration"),
            balance=data.get("balance"),
        )

    def wait_for_otp(
        self,
        order_id: str,
        poll_interval: float = 3.0,
        max_wait_seconds: int = 180,
        stop_check: Callable[[], bool] | None = None,
        on_poll: Callable[[OrderStatus, int], None] | None = None,
    ) -> OrderStatus:
        """Poll /check/:id until status becomes success/cancelled/expired or timeout."""
        started = time.monotonic()
        attempt = 0
        last_status = OrderStatus(
            order_id=order_id,
            phone="",
            status="pending",
            otp=None,
            sms_content=None,
            expiration=None,
        )
        while True:
            if stop_check and stop_check():
                return last_status
            attempt += 1
            last_status = self.check_order(order_id)
            if on_poll:
                on_poll(last_status, attempt)
            if last_status.status in ("success", "cancelled", "expired") or last_status.otp:
                return last_status
            if time.monotonic() - started >= max_wait_seconds:
                return last_status
            time.sleep(poll_interval)

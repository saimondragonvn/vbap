"""Configuration loader for VBAP HupSMS + MuMu automation tool."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"

DEFAULT_ADB_CANDIDATES = (
    r"D:\Program Files\Netease\MuMuPlayer\nx_device\12.0\shell\adb.exe",
    r"C:\Program Files\Netease\MuMuPlayer\nx_device\12.0\shell\adb.exe",
    r"D:\Program Files\Netease\MuMuPlayer\nx_main\adb.exe",
    r"C:\Program Files\Netease\MuMuPlayer\nx_main\adb.exe",
)

DEFAULT_MUMU_MANAGER_CANDIDATES = (
    r"D:\Program Files\Netease\MuMuPlayer\nx_main\MuMuManager.exe",
    r"C:\Program Files\Netease\MuMuPlayer\nx_main\MuMuManager.exe",
    r"D:\Program Files\Netease\MuMuPlayer\nx_device\12.0\shell\MuMuManager.exe",
    r"C:\Program Files\Netease\MuMuPlayer\nx_device\12.0\shell\MuMuManager.exe",
)


def load_dotenv(env_file: Path = ENV_PATH) -> dict[str, str]:
    """Load key=value pairs from .env without overriding existing process env."""
    loaded: dict[str, str] = {}
    if not env_file.exists():
        return loaded

    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        loaded[key] = value
        os.environ.setdefault(key, value)
    return loaded


def _resolve_executable(env_value: str, candidates: tuple[str, ...]) -> str:
    if env_value and Path(env_value).exists():
        return env_value
    for candidate in candidates:
        if Path(candidate).exists():
            return candidate
    return env_value or candidates[0]


def _parse_int_env(name: str, default: int, minimum: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _parse_float_env(name: str, default: float, minimum: float = 0.0) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        return default


def _parse_int_list_env(name: str) -> tuple[int, ...]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return ()
    result: list[int] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            val = int(token)
        except ValueError:
            continue
        if val > 0 and val not in result:
            result.append(val)
    return tuple(result)


@dataclass(frozen=True)
class AppConfig:
    api_key: str
    base_url: str
    adb_path: str
    mumu_manager_path: str
    default_instance: str
    default_fullname: str = ""
    default_dob: str = "13/02/2000"
    default_password: str = ""
    default_mmor_script: str = "VBAP(1).mmor"
    default_company: str = "Doanh Nghiệp Khác"
    default_location: str = "Hà Nội"
    default_target_user: str = "giahoaino1"
    default_corn_amount: int = 20
    otp_timeout_seconds: int = 180
    poll_interval_seconds: float = 4.0
    max_phone_retries: int = 5
    fallback_service_ids: tuple[int, ...] = ()
    timeout_switch_threshold: int = 2
    phone_blacklist_path: str = "data/used_phones.json"
    phone_blacklist_ttl_seconds: int = 604800
    otp_log_path: str = "logs/otp_orders.jsonl"
    no_number_wait_seconds: float = 15.0
    no_number_max_wait_seconds: float = 60.0
    no_number_max_retries: int = 10
    timeout_retry_cooldown_seconds: float = 5.0
    otp_resend_after_seconds: float = 65.0
    otp_max_resends: int = 1
    max_fallback_price: int = 0

    @property
    def masked_api_key(self) -> str:
        if not self.api_key:
            return "(chưa cấu hình)"
        if len(self.api_key) <= 10:
            return "***"
        return f"{self.api_key[:6]}...{self.api_key[-4:]}"


def load_config() -> AppConfig:
    load_dotenv()
    api_key = os.getenv("HUPSMS_API_KEY", "").strip()
    base_url = os.getenv("HUPSMS_BASE_URL", "https://hupsms.com").rstrip("/")
    adb_path = _resolve_executable(
        os.getenv("MUMU_ADB_PATH", "").strip(),
        DEFAULT_ADB_CANDIDATES,
    )
    mumu_manager_path = _resolve_executable(
        os.getenv("MUMU_MANAGER_PATH", "").strip(),
        DEFAULT_MUMU_MANAGER_CANDIDATES,
    )
    default_instance = os.getenv("MUMU_DEFAULT_INSTANCE", "vbap1").strip()
    default_fullname = os.getenv("VBAP_DEFAULT_FULLNAME", "").strip()
    default_dob = os.getenv("VBAP_DEFAULT_DOB", "13/02/2000").strip()
    default_password = os.getenv("VBAP_DEFAULT_PASSWORD", "").strip()
    default_mmor_script = os.getenv("MUMU_DEFAULT_MMOR", "VBAP(1).mmor").strip()
    default_company = os.getenv("VBAP_DEFAULT_COMPANY", "Doanh Nghiệp Khác").strip()
    default_location = os.getenv("VBAP_DEFAULT_LOCATION", "Hà Nội").strip()
    default_target_user = os.getenv("VBAP_TARGET_USER", "giahoaino1").strip()
    default_corn_amount = _parse_int_env("VBAP_CORN_AMOUNT", 20, minimum=1)
    otp_timeout_seconds = _parse_int_env("OTP_TIMEOUT_SECONDS", 180, minimum=10)
    poll_interval_seconds = _parse_float_env("POLL_INTERVAL_SECONDS", 4.0, minimum=0.5)
    max_phone_retries = _parse_int_env("MAX_PHONE_RETRIES", 5, minimum=1)
    fallback_service_ids = _parse_int_list_env("FALLBACK_SERVICE_IDS")
    timeout_switch_threshold = _parse_int_env("TIMEOUT_SWITCH_THRESHOLD", 2, minimum=1)
    phone_blacklist_path = os.getenv("PHONE_BLACKLIST_PATH", "data/used_phones.json").strip() or "data/used_phones.json"
    phone_blacklist_ttl_seconds = _parse_int_env("PHONE_BLACKLIST_TTL_SECONDS", 604800, minimum=0)
    otp_log_path = os.getenv("OTP_LOG_PATH", "logs/otp_orders.jsonl").strip() or "logs/otp_orders.jsonl"
    no_number_wait_seconds = _parse_float_env("NO_NUMBER_WAIT_SECONDS", 15.0, minimum=1.0)
    no_number_max_wait_seconds = _parse_float_env("NO_NUMBER_MAX_WAIT_SECONDS", 60.0, minimum=no_number_wait_seconds)
    no_number_max_retries = _parse_int_env("NO_NUMBER_MAX_RETRIES", 10, minimum=0)
    timeout_retry_cooldown_seconds = _parse_float_env("TIMEOUT_RETRY_COOLDOWN_SECONDS", 5.0, minimum=0.0)
    otp_resend_after_seconds = _parse_float_env("OTP_RESEND_AFTER_SECONDS", 65.0, minimum=0.0)
    otp_max_resends = _parse_int_env("OTP_MAX_RESENDS", 1, minimum=0)
    max_fallback_price = _parse_int_env("MAX_FALLBACK_PRICE", 0, minimum=0)
    return AppConfig(
        api_key=api_key,
        base_url=base_url,
        adb_path=adb_path,
        mumu_manager_path=mumu_manager_path,
        default_instance=default_instance,
        default_fullname=default_fullname,
        default_dob=default_dob,
        default_password=default_password,
        default_mmor_script=default_mmor_script,
        default_company=default_company,
        default_location=default_location,
        default_target_user=default_target_user,
        default_corn_amount=default_corn_amount,
        otp_timeout_seconds=otp_timeout_seconds,
        poll_interval_seconds=poll_interval_seconds,
        max_phone_retries=max_phone_retries,
        fallback_service_ids=fallback_service_ids,
        timeout_switch_threshold=timeout_switch_threshold,
        phone_blacklist_path=phone_blacklist_path,
        phone_blacklist_ttl_seconds=phone_blacklist_ttl_seconds,
        otp_log_path=otp_log_path,
        no_number_wait_seconds=no_number_wait_seconds,
        no_number_max_wait_seconds=no_number_max_wait_seconds,
        no_number_max_retries=no_number_max_retries,
        timeout_retry_cooldown_seconds=timeout_retry_cooldown_seconds,
        otp_resend_after_seconds=otp_resend_after_seconds,
        otp_max_resends=otp_max_resends,
        max_fallback_price=max_fallback_price,
    )

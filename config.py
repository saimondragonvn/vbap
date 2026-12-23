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
    default_target_user: str = "giahoai"
    default_corn_amount: int = 20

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
    default_target_user = os.getenv("VBAP_TARGET_USER", "giahoai").strip()
    try:
        default_corn_amount = int(os.getenv("VBAP_CORN_AMOUNT", "20").strip())
    except ValueError:
        default_corn_amount = 20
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
    )

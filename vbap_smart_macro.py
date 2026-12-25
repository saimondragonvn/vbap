"""UI-aware Smart Macro for VBAP app (avoids blind coordinates and lag mis-clicks).

Currently automates:
1. Change profile avatar (ProfileScreen -> Đổi ảnh đại diện -> Mở thư viện -> pick photo -> Thêm -> Upload ↑).
2. Edit profile (ProfileSettingScreen -> Thông tin cá nhân -> EditProfileScreen):
   - Select Doanh nghiệp/Tổ chức * (default: 'Doanh Nghiệp Khác').
   - Select Địa danh * (default: 'Hà Nội').
   - Tap 'Lưu' and wait for save confirmation.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import random
import re
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from mumu_controller import MuMuController, MuMuError, MuMuInstance

logger = logging.getLogger("vbap.smart_macro")

BASE_REPO_DIR = Path(__file__).resolve().parent
DEFAULT_POST_FILE = BASE_REPO_DIR / "default_post.txt"
DEFAULT_DATA_POST_FILE = BASE_REPO_DIR / "data" / "post_content.txt"
DEFAULT_PERF_CONFIG_PATH = BASE_REPO_DIR / "config" / "performance.json"
DEFAULT_SETTINGS_CONFIG_PATH = BASE_REPO_DIR / "config" / "settings.json"


def load_settings_config(path: str | Path = DEFAULT_SETTINGS_CONFIG_PATH) -> dict[str, Any]:
    """Load strict state-machine, paste-tier, and watchdog constants from `config/settings.json`."""
    defaults: dict[str, Any] = {
        "version": "1.0.0",
        "target_post_url": "https://web.vbap.vn/posts/01MAK5H0K0T4QF3N14F7JMB81D",
        "target_user": "giahoaino1",
        "follow_post_author": True,
        "single_drop_amount": 20,
        "max_drop_reload_attempts": 2,
        "max_mission_redo_cycles": 1,
        "post_step_timeout": 45,
        "paste_tier_timeout": 8,
        "profile_reload_timeout": 10,
        "app_relaunch_timeout": 12,
        "redo_settle_wait_seconds": 3.5,
        "post_redo_max_reloads": 1,
        "adb_command_timeout": 15,
        "post_content_path": "data/post_content.txt",
        "accounts_tracker_path": "data/accounts_tracker.json",
        "debug_paste_dir": "logs/debug_paste",
        "debug_incomplete_dir": "logs/debug_incomplete",
    }
    cfg_path = Path(path)
    if not cfg_path.exists():
        return defaults
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            defaults.update({k: v for k, v in raw.items() if k in defaults})
    except (OSError, json.JSONDecodeError):
        pass
    return defaults


def ensure_vbap_hashtag(text: str) -> str:
    """Ensure post content is non-empty and always contains `#vbap`."""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    if "#vbap" not in cleaned.lower():
        return f"{cleaned}\n\n#vbap"
    return cleaned


class IncompleteCornLogoutBlockedError(MuMuError):
    """
    Raised when 20-corn single drop is still unconfirmed after 2 reloads + mission redo,
    or when any code path attempts to log out while `can_logout_guard` is False.
    Forces all outer runners (RecoveryRunner, MultiMuMuMacroRunner, finally blocks) to HALT
    without logging out the account.
    """

    block_recovery_and_logout: bool = True

    def __init__(
        self,
        message: str,
        *,
        corn_dropped: int = 0,
        target_amount: int = 20,
        artifacts: dict[str, str] | None = None,
        tracker_record: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.corn_dropped = int(corn_dropped)
        self.target_amount = int(target_amount)
        self.artifacts = artifacts
        self.tracker_record = tracker_record


@dataclass(frozen=True)
class PasteResult:
    ok: bool
    tier_used: int
    method: str
    verified_text: str = ""
    has_vbap: bool = False
    publish_enabled: bool = False
    elapsed_ms: float = 0.0
    debug_artifacts: dict[str, str] | None = None
    message: str = ""


class AccountTrackerStore:
    """Thread-safe atomic JSON ledger (`data/accounts_tracker.json`) tracking corn & logout status."""

    _GLOBAL_LOCK = threading.Lock()

    def __init__(self, path: str | Path = BASE_REPO_DIR / "data" / "accounts_tracker.json"):
        p = Path(path)
        self.path = p if p.is_absolute() else (BASE_REPO_DIR / p)

    def load(self) -> dict[str, Any]:
        with self._GLOBAL_LOCK:
            return self._load_unlocked()

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"accounts": {}, "updated_at": None}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("accounts"), dict):
                return raw
        except (OSError, json.JSONDecodeError):
            pass
        return {"accounts": {}, "updated_at": None}

    def _save_unlocked(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    def record_account(
        self,
        *,
        device_id: str,
        serial: str,
        status: str,
        logged_out: bool,
        corn_dropped: int,
        target_amount: int = 20,
        phone: str = "",
        order_id: str = "",
        display_name: str = "",
        target_post_url: str = "",
        target_user: str = "",
        reload_attempts: int = 0,
        redo_cycles: int = 0,
        note: str = "",
        artifacts: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        account_key = (phone or "").strip() or f"{device_id}:{serial}"
        entry: dict[str, Any] = {
            "account_key": account_key,
            "device_id": device_id,
            "serial": serial,
            "phone": (phone or "").strip(),
            "order_id": (order_id or "").strip(),
            "display_name": (display_name or "").strip(),
            "status": status,
            "logged_out": bool(logged_out),
            "corn_dropped": int(corn_dropped),
            "target_amount": int(target_amount),
            "target_post_url": (target_post_url or "").strip(),
            "target_user": (target_user or "").strip(),
            "reload_attempts": int(reload_attempts),
            "redo_cycles": int(redo_cycles),
            "note": str(note or ""),
            "artifacts": dict(artifacts) if artifacts else None,
            "updated_at": now_iso,
        }
        with self._GLOBAL_LOCK:
            data = self._load_unlocked()
            data["updated_at"] = now_iso
            data["accounts"][account_key] = entry
            self._save_unlocked(data)
        return entry


def load_perf_config(path: str | Path = DEFAULT_PERF_CONFIG_PATH) -> dict[str, Any]:
    """Load post-OTP speed & 20-corn guarantee parameters from `config/performance.json`."""
    defaults: dict[str, Any] = {
        "poll_interval": 0.25,
        "action_delay": 0.25,
        "step_timeout": 12.0,
        "target_amount": 20,
        "max_retries": 3,
        "post_otp_delay": 0.15,
        "otp_confirm_poll_interval": 0.25,
        "overlay_wait_after_name": 2.5,
        "overlay_wait_after_task": 2.0,
        "balance_refresh_wait": 1.0,
        "long_press_duration_ms": 700,
        "fast_skip_pre_balance_check": True,
        "corn_tiers": [100, 50, 20, 10, 5],
    }
    cfg_path = Path(path)
    if not cfg_path.exists():
        return defaults
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            defaults.update({k: v for k, v in raw.items() if k in defaults})
    except (OSError, json.JSONDecodeError):
        pass
    return defaults


def compute_optimal_gift_plan(
    remaining: int,
    available_tiers: tuple[int, ...] | list[int] = (100, 50, 20, 10, 5),
    *,
    max_affordable: int | None = None,
) -> list[int]:
    """
    Compute fewest-tap exact gift bundle sequence summing to <= `remaining` (never oversends).
    Example: remaining=20 -> [20]; remaining=15 -> [10, 5]; remaining=35 -> [20, 10, 5].
    """
    if remaining <= 0:
        return []
    budget = remaining if max_affordable is None else min(remaining, max(0, int(max_affordable)))
    if budget <= 0:
        return []
    sorted_tiers = sorted({int(t) for t in available_tiers if int(t) > 0}, reverse=True)
    plan: list[int] = []
    left = budget
    for tier in sorted_tiers:
        if left >= tier:
            cnt, left = divmod(left, tier)
            plan.extend([tier] * cnt)
    return plan


@dataclass(frozen=True)
class SmartMacroConfig:
    display_name: str = ""  # used on UpdateDisplayNameScreen after OTP on brand-new accounts
    change_avatar: bool = True
    randomize_avatar: bool = True
    avatar_tile_index: int = 0  # used when randomize_avatar=False
    company: str = "Doanh Nghiệp Khác"
    location: str = "Hà Nội"
    save_profile: bool = True
    create_post: bool = True
    post_text: str = ""
    post_image_number: int = 5  # 1-based gallery photo index (5 = ảnh số 5)
    drop_corn: bool = True
    target_user: str = "giahoaino1"
    target_post_url: str = ""
    follow_post_author: bool = True
    corn_amount: int = 20  # single drop 20 corn
    logout_and_recreate: bool = True
    account_phone: str = ""
    account_order_id: str = ""


def load_default_post_text(path: Path | None = None) -> str:
    if path is not None and Path(path).exists():
        return ensure_vbap_hashtag(Path(path).read_text(encoding="utf-8"))
    settings = load_settings_config()
    rel_post = Path(str(settings.get("post_content_path") or "data/post_content.txt"))
    data_post = rel_post if rel_post.is_absolute() else (BASE_REPO_DIR / rel_post)
    if data_post.exists():
        txt = data_post.read_text(encoding="utf-8").strip()
        if txt:
            return ensure_vbap_hashtag(txt)
    if DEFAULT_POST_FILE.exists():
        return ensure_vbap_hashtag(DEFAULT_POST_FILE.read_text(encoding="utf-8"))
    return ""


def _parse_xml(xml_text: str) -> ET.Element | None:
    if not xml_text:
        return None
    idx = xml_text.find("<?xml")
    if idx != -1:
        xml_text = xml_text[idx:]
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError:
        return None


def _parse_rect(bounds: str) -> tuple[int, int, int, int] | None:
    m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds or "")
    if not m:
        return None
    x1, y1, x2, y2 = map(int, m.groups())
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def _center(rect: tuple[int, int, int, int]) -> tuple[int, int]:
    return (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2


def _find_node_by_labels(
    xml_text: str,
    labels: tuple[str, ...],
    *,
    exact: bool = True,
    require_clickable: bool = False,
    min_y: int = 0,
    max_y: int | None = None,
    prefer_bottom: bool = False,
) -> tuple[tuple[int, int], str, dict[str, str]] | None:
    root = _parse_xml(xml_text)
    if root is None:
        return None

    targets = tuple(lbl.strip().lower() for lbl in labels if lbl.strip())
    matches: list[tuple[tuple[int, int], str, dict[str, str]]] = []

    for node in root.iter("node"):
        if require_clickable and node.attrib.get("clickable") != "true":
            continue
        if node.attrib.get("enabled", "true") != "true":
            continue
        rect = _parse_rect(node.attrib.get("bounds", ""))
        if not rect:
            continue
        cx, cy = _center(rect)
        if cy < min_y or (max_y is not None and cy > max_y):
            continue

        txt = (node.attrib.get("text") or "").strip()
        desc = (node.attrib.get("content-desc") or "").strip()
        low_t, low_d = txt.lower(), desc.lower()

        hit = False
        if exact:
            hit = low_t in targets or low_d in targets
        else:
            hit = any(t in low_t or t in low_d for t in targets)
        if hit:
            matches.append(((cx, cy), desc or txt, dict(node.attrib)))

    if not matches:
        return None
    matches.sort(key=lambda item: item[0][1], reverse=prefer_bottom)
    return matches[0]


def _find_gallery_tiles(
    xml_text: str,
    screen_w: int,
    screen_h: int,
    region_cfg: dict[str, float] | None = None,
) -> list[tuple[int, int]]:
    """Find square photo grid tiles in VBAP's in-app gallery bottom sheet using relative ratios."""
    root = _parse_xml(xml_text)
    if root is None:
        return []
    cfg = region_cfg or {}
    min_y = int(round(screen_h * float(cfg.get("min_y_ratio", 0.125))))
    min_w = int(round(screen_w * float(cfg.get("min_w_ratio", 0.222))))
    max_w = int(round(screen_w * float(cfg.get("max_w_ratio", 0.40))))
    min_h = int(round(screen_h * float(cfg.get("min_h_ratio", 0.09375))))
    max_h = int(round(screen_h * float(cfg.get("max_h_ratio", 0.225))))
    row_bucket = max(12, int(round(screen_h * float(cfg.get("row_bucket_ratio", 0.0375)))))

    tiles: list[tuple[int, int]] = []
    for node in root.iter("node"):
        if node.attrib.get("clickable") != "true":
            continue
        rect = _parse_rect(node.attrib.get("bounds", ""))
        if not rect:
            continue
        x1, y1, x2, y2 = rect
        w, h = x2 - x1, y2 - y1
        if y1 >= min_y and min_w <= w <= max_w and min_h <= h <= max_h:
            tiles.append(_center(rect))
    tiles.sort(key=lambda pt: (pt[1] // row_bucket, pt[0]))
    return tiles


def _parse_label_y(bounds: str) -> int | None:
    """Return vertical center of a TextView label, allowing clipped y2==y1 at scroll top."""
    m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds or "")
    if not m:
        return None
    x1, y1, x2, y2 = map(int, m.groups())
    if x2 <= x1 or y2 < y1:
        return None
    return (y1 + y2) // 2


def _find_edit_below_label(
    xml_text: str,
    label_prefix: str,
    placeholder_hint: str = "",
    value_hint: str = "",
) -> tuple[tuple[int, int], str] | None:
    """Locate the EditText under a TextView label OR matching placeholder/current value hint."""
    root = _parse_xml(xml_text)
    if root is None:
        return None
    prefix = label_prefix.strip().lower()
    hint = placeholder_hint.strip().lower()
    vhint = value_hint.strip().lower()
    label_y: int | None = None
    edits: list[tuple[tuple[int, int], str]] = []
    max_h = 0

    for node in root.iter("node"):
        r_all = _parse_rect(node.attrib.get("bounds", ""))
        if r_all and r_all[3] > max_h:
            max_h = r_all[3]
        cls = node.attrib.get("class", "")
        txt = (node.attrib.get("text") or "").strip()
        if "TextView" in cls and txt.lower().startswith(prefix):
            ly = _parse_label_y(node.attrib.get("bounds", ""))
            if ly is not None:
                label_y = ly
        elif "EditText" in cls:
            rect = _parse_rect(node.attrib.get("bounds", ""))
            if rect:
                edits.append((_center(rect), txt))

    if hint:
        for e in edits:
            if hint in e[1].lower():
                return e
    if label_y is not None:
        max_dy = max(120, int(round(max_h * 0.15))) if max_h > 0 else 240
        candidates = [e for e in edits if 0 < (e[0][1] - label_y) <= max_dy]
        if candidates:
            candidates.sort(key=lambda e: e[0][1] - label_y)
            return candidates[0]
    if vhint:
        for e in edits:
            if e[1].strip().lower() == vhint:
                return e
    return None


def _find_edit_box(xml_text: str, *, min_y: int = 0, max_y: int | None = None) -> tuple[int, int] | None:
    """Find the largest enabled EditText inside [min_y, max_y] (used for composer content box)."""
    root = _parse_xml(xml_text)
    if root is None:
        return None
    candidates: list[tuple[int, tuple[int, int]]] = []
    for node in root.iter("node"):
        if "EditText" not in node.attrib.get("class", ""):
            continue
        if node.attrib.get("enabled", "true") != "true":
            continue
        rect = _parse_rect(node.attrib.get("bounds", ""))
        if not rect:
            continue
        cx, cy = _center(rect)
        if cy >= min_y and (max_y is None or cy <= max_y):
            area = (rect[2] - rect[0]) * (rect[3] - rect[1])
            candidates.append((area, (cx, cy)))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _inspect_composer_xml(xml_text: str, post_text: str, screen_h: int) -> dict[str, Any]:
    """
    Inspect VBAP 'Bài viết mới' bottom sheet XML in one pass:
    - detects whether composer is open vs closed vs replaced by task-complete popup
    - verifies whether pasted post_text & attached image actually landed
    - extracts safe lower-half click point for 'Đăng' (clears top overlay y<=144) and neutral header point
    """
    low = (xml_text or "").lower()
    has_task_popup = any(
        k in low for k in ("bạn đã hoàn thành nhiệm vụ", "đăng bài lần đầu", "chúc mừng")
    )
    is_open = bool(
        xml_text
        and not has_task_popup
        and (
            ("design_bottom_sheet" in low and ("bài viết mới" in low or "nhập nội dung" in low))
            or ("bài viết mới" in low and 'content-desc="đăng"' in low)
        )
    )
    res: dict[str, Any] = {
        "is_open": is_open,
        "has_task_popup": has_task_popup,
        "has_text": False,
        "has_image": False,
        "publish_enabled": False,
        "publish_disabled": False,
        "publish_safe_pt": None,
        "header_neutral_pt": None,
    }
    if not xml_text:
        return res

    root = _parse_xml(xml_text)
    if root is None:
        return res

    lines = [ln.strip() for ln in (post_text or "").splitlines() if ln.strip()]
    first_snip = lines[0][:14].lower() if lines else ""
    last_snip = lines[-1][-12:].lower() if lines else ""
    min_len = min(20, len((post_text or "").strip()))
    max_pub_y = int(round(screen_h * 0.24)) if screen_h > 0 else 400

    for node in root.iter("node"):
        cls = node.attrib.get("class", "")
        txt = (node.attrib.get("text") or "").strip()
        desc = (node.attrib.get("content-desc") or "").strip()
        low_t, low_d = txt.lower(), desc.lower()
        rect = _parse_rect(node.attrib.get("bounds", ""))

        if "EditText" in cls and txt:
            if low_t not in ("nhập nội dung....", "nhập nội dung...", "nhập nội dung"):
                if (first_snip and first_snip in low_t) or (last_snip and last_snip in low_t) or len(txt) >= max(4, min_len):
                    res["has_text"] = True
        elif "HorizontalScrollView" in cls:
            for sub in node.iter("node"):
                if "ImageView" in sub.attrib.get("class", ""):
                    res["has_image"] = True
                    break
        elif low_t == "bài viết mới" and rect and rect[3] <= max_pub_y:
            res["header_neutral_pt"] = _center(rect)
        elif (low_d == "đăng" or low_t == "đăng") and rect:
            x1, y1, x2, y2 = rect
            cx, cy = _center(rect)
            if cy <= max_pub_y:
                is_en = node.attrib.get("enabled", "true") == "true"
                is_clk = node.attrib.get("clickable") == "true"
                if low_d == "đăng" and is_clk and is_en:
                    res["publish_enabled"] = True
                    # Lower 65% of button bounds stays safely below the top drag-handle overlay ([0,48][900,144])
                    safe_y = min(y2 - 4, max(cy, int(round(y1 + (y2 - y1) * 0.65))))
                    res["publish_safe_pt"] = (cx, safe_y)
                elif not is_en:
                    res["publish_disabled"] = True
    return res


def _find_clickable_in_rect(
    xml_text: str,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    *,
    desc_hints: tuple[str, ...] = (),
    prefer: str = "first",  # "left" | "right" | "top" | "bottom" | "center" | "first"
    target_x: int | None = None,
    screen_size: tuple[int, int] | None = None,
    max_container_ratios: tuple[float, float] = (0.91, 0.5),
) -> tuple[int, int] | None:
    """Find an actual clickable UI button/ViewGroup inside region [x1, y1, x2, y2]."""
    root = _parse_xml(xml_text)
    if root is None:
        return None
    hints = tuple(h.strip().lower() for h in desc_hints if h.strip())
    hinted: list[tuple[int, int]] = []
    others: list[tuple[int, int]] = []
    max_cw = int(round(screen_size[0] * max_container_ratios[0])) if screen_size else 999999
    max_ch = int(round(screen_size[1] * max_container_ratios[1])) if screen_size else 999999
    for node in root.iter("node"):
        if node.attrib.get("clickable") != "true":
            continue
        if node.attrib.get("enabled", "true") != "true":
            continue
        rect = _parse_rect(node.attrib.get("bounds", ""))
        if not rect:
            continue
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        # Skip full-screen overlay containers relative to live screen dimensions
        if w > max_cw and h > max_ch:
            continue
        cx, cy = _center(rect)
        if not (x1 <= cx <= x2 and y1 <= cy <= y2):
            continue
        low_d = (node.attrib.get("content-desc") or "").strip().lower()
        low_t = (node.attrib.get("text") or "").strip().lower()
        if hints and any(h in low_d or h in low_t for h in hints):
            hinted.append((cx, cy))
        else:
            others.append((cx, cy))

    pool = hinted or others
    if not pool:
        return None
    if prefer == "left":
        pool.sort(key=lambda p: p[0])
    elif prefer == "right":
        pool.sort(key=lambda p: p[0], reverse=True)
    elif prefer == "top":
        pool.sort(key=lambda p: p[1])
    elif prefer == "bottom":
        pool.sort(key=lambda p: p[1], reverse=True)
    elif prefer == "center" and target_x is not None:
        pool.sort(key=lambda p: abs(p[0] - target_x))
    return pool[0]


def _find_bottom_tab_point(xml_text: str, which: str, screen_w: int, screen_h: int) -> tuple[int, int] | None:
    """Locate 'home' or 'profile' tab button from live XML (by label first, then bottom tab bar row)."""
    labels = ("Trang chủ", "Home") if which == "home" else ("Hồ sơ", "Cá nhân", "Profile")
    hit = _find_node_by_labels(xml_text, labels, exact=False, min_y=int(screen_h * 0.85))
    if hit:
        return hit[0]

    root = _parse_xml(xml_text)
    if root is None:
        return None
    tabs: list[tuple[int, int]] = []
    min_y = int(screen_h * 0.88)
    for node in root.iter("node"):
        if node.attrib.get("clickable") != "true":
            continue
        rect = _parse_rect(node.attrib.get("bounds", ""))
        if not rect:
            continue
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        cx, cy = _center(rect)
        if cy >= min_y and int(round(screen_w * 0.055)) <= w <= int(screen_w * 0.30) and int(round(screen_h * 0.025)) <= h <= int(round(screen_h * 0.1125)):
            tabs.append((cx, cy))
    if len(tabs) >= 4:
        tabs.sort(key=lambda p: p[0])
        return tabs[0] if which == "home" else tabs[-1]
    return None


def _find_search_input(xml_text: str) -> tuple[int, int] | None:
    root = _parse_xml(xml_text)
    if root is None:
        return None
    for node in root.iter("node"):
        if "EditText" in node.attrib.get("class", ""):
            txt = (node.attrib.get("text") or "").lower()
            if "tìm" in txt or "search" in txt:
                rect = _parse_rect(node.attrib.get("bounds", ""))
                if rect:
                    return _center(rect)
    return None


def _parse_vn_int(text: str) -> int | None:
    """Parse Vietnamese formatted integer (e.g. '20', '1.278', '1,278') -> int."""
    cleaned = (text or "").strip().replace(".", "").replace(",", "").replace(" ", "")
    return int(cleaned) if cleaned.isdigit() else None


def _read_profile_corn_balance(xml_text: str) -> int | None:
    """Read exact corn balance displayed directly below 'Tổng số bắp' on ProfileScreen."""
    root = _parse_xml(xml_text)
    if root is None:
        return None
    label_rect: tuple[int, int, int, int] | None = None
    numbers: list[tuple[tuple[int, int], int]] = []
    for node in root.iter("node"):
        if "TextView" not in node.attrib.get("class", ""):
            continue
        txt = (node.attrib.get("text") or "").strip()
        rect = _parse_rect(node.attrib.get("bounds", ""))
        if not txt or not rect:
            continue
        if "tổng số bắp" in txt.lower():
            label_rect = rect
        else:
            val = _parse_vn_int(txt)
            if val is not None:
                numbers.append((_center(rect), val))

    if label_rect is None:
        return None
    lx1, _ly1, lx2, ly2 = label_rect
    candidates = [
        (cy - ly2, val)
        for (cx, cy), val in numbers
        if (lx1 - 20) <= cx <= (lx2 + 20) and 0 <= (cy - ly2) <= 130
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _read_post_corn_count(
    xml_text: str,
    corn_y: int,
    screen_w: int,
    screen_h: int,
    corn_cfg: dict[str, float] | None = None,
) -> int | None:
    """Read total corn counter on the right side of the same action bar row as 'Tặng bắp'."""
    root = _parse_xml(xml_text)
    if root is None:
        return None
    cfg = corn_cfg or {}
    min_x = int(round(screen_w * float(cfg.get("min_x_ratio", 0.611))))
    max_dy = int(round(screen_h * float(cfg.get("dy_ratio", 0.0281))))
    candidates: list[tuple[int, int]] = []
    for node in root.iter("node"):
        if "TextView" not in node.attrib.get("class", ""):
            continue
        txt = (node.attrib.get("text") or "").strip()
        val = _parse_vn_int(txt)
        if val is None:
            continue
        rect = _parse_rect(node.attrib.get("bounds", ""))
        if not rect:
            continue
        cx, cy = _center(rect)
        if cx >= min_x and abs(cy - corn_y) <= max_dy:
            candidates.append((cx, val))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _activity_name(focus_line: str) -> str:
    if not focus_line or "/" not in focus_line:
        return ""
    part = focus_line.split("/")[-1].strip().rstrip("}")
    return part.split()[-1].split(".")[-1]


class VBAPSmartMacro:
    """UI-aware Smart Macro runner for VBAP emulator instances."""

    def __init__(
        self,
        mumu: MuMuController,
        perf_config_path: str | Path = DEFAULT_PERF_CONFIG_PATH,
        settings_config_path: str | Path = DEFAULT_SETTINGS_CONFIG_PATH,
    ):
        self.mumu = mumu
        self.ui = mumu.ui
        self.perf = load_perf_config(perf_config_path)
        self.settings = load_settings_config(settings_config_path)
        tracker_rel = Path(str(self.settings.get("accounts_tracker_path") or "data/accounts_tracker.json"))
        self.tracker = AccountTrackerStore(
            tracker_rel if tracker_rel.is_absolute() else (BASE_REPO_DIR / tracker_rel)
        )
        self.last_timings_ms: dict[str, float] = {}
        # Hard logout guard state per serial: ONLY unlocked after verified 20-corn single drop!
        self._can_logout_guard: dict[str, bool] = {}
        self._incomplete_corn_locked_serials: set[str] = set()
        self._last_corn_dropped: dict[str, int] = {}
        self._last_reload_attempts: dict[str, int] = {}
        self._last_redo_cycles: dict[str, int] = {}

    def can_logout(self, serial: str) -> bool:
        """Return True strictly when 20-corn delivery has been verified and serial is not incomplete-locked."""
        if serial in self._incomplete_corn_locked_serials:
            return False
        return bool(self._can_logout_guard.get(serial, False))

    def _resolve_repo_dir(self, key: str, default_rel: str) -> Path:
        raw = Path(str(self.settings.get(key) or default_rel))
        return raw if raw.is_absolute() else (BASE_REPO_DIR / raw)

    def _save_debug_artifacts(
        self,
        serial: str,
        device_id: str,
        tag: str,
        *,
        debug_dir: Path,
        error_message: str = "",
    ) -> dict[str, str]:
        """Save PNG screenshot + UI hierarchy XML + JSON summary into `debug_dir` without throwing."""
        safe_dev = re.sub(r"[^a-zA-Z0-9_.-]+", "_", device_id or "vm").strip("_") or "vm"
        safe_tag = re.sub(r"[^a-zA-Z0-9_.-]+", "_", tag or "debug").strip("_") or "debug"
        debug_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:-3]
        base = debug_dir / f"{stamp}_{safe_dev}_{safe_tag}"
        saved: dict[str, str] = {"dir": str(debug_dir)}

        try:
            xml_text = self.mumu.dump_ui_xml(serial, timeout=5, retries=1, compressed=False)
            if xml_text:
                xml_path = base.with_suffix(".xml")
                xml_path.write_text(xml_text, encoding="utf-8")
                saved["xml"] = str(xml_path)
        except Exception:
            pass

        png_path = base.with_suffix(".png")
        wrote_png = False
        try:
            dev = self.mumu.get_u2_device(serial)
            if dev is not None:
                with self.mumu._get_serial_lock(serial):
                    img = dev.screenshot()
                if img is not None:
                    img.save(str(png_path))
                    img.close()
                    saved["png"] = str(png_path)
                    wrote_png = True
        except Exception:
            pass

        if not wrote_png and hasattr(self.mumu, "adb_path"):
            try:
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                proc = subprocess.run(
                    [self.mumu.adb_path, "-s", serial, "exec-out", "screencap", "-p"],
                    capture_output=True,
                    timeout=15,
                    creationflags=creationflags,
                )
                if proc.returncode == 0 and proc.stdout.startswith(b"\x89PNG"):
                    png_path.write_bytes(proc.stdout)
                    saved["png"] = str(png_path)
            except Exception:
                pass

        meta_path = base.with_suffix(".json")
        try:
            meta_path.write_text(
                json.dumps(
                    {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "device_id": device_id,
                        "serial": serial,
                        "tag": tag,
                        "error": str(error_message),
                        "artifacts": dict(saved),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            saved["meta"] = str(meta_path)
        except Exception:
            pass
        return saved

    def _safe_dump(self, serial: str, retries: int = 3, timeout: int = 12, compressed: bool = False) -> str:
        return self.mumu.dump_ui_xml(serial, timeout=timeout, retries=retries, compressed=compressed)

    def _tap_back_button(self, serial: str, *, allow_keyevent: bool = True) -> None:
        """Tap the actual top-left Back button node via XML (falls back to hardware BACK on sub-screens)."""
        w, h = self.mumu.get_screen_size(serial)
        try:
            xml = self.mumu.dump_ui_xml(serial, timeout=6, retries=2, compressed=False)
            pt = _find_clickable_in_rect(
                xml,
                0,
                0,
                int(w * 0.22),
                int(h * 0.14),
                desc_hints=("Quay lại", "Back", "Navigate up", "Đóng", "Hủy"),
                prefer="left",
            )
            if pt:
                self.mumu.adb_tap(serial, pt[0], pt[1])
                return
        except Exception:
            pass
        if allow_keyevent:
            self.mumu._adb(["shell", "input", "keyevent", "4"], serial=serial)
        else:
            raise MuMuError("Không tìm thấy nút Quay lại trên màn hình.")

    def _tap_bottom_tab(self, serial: str, which: str) -> None:
        """Tap 'home' or 'profile' tab via verified `content-desc` selector in `config/selectors.json`."""
        key = "nav.home_tab" if which == "home" else "nav.profile_tab"
        hit = self.ui.find_element(serial, key, timeout=2.5)
        if hit is not None:
            self.mumu.adb_tap(serial, hit[1][0], hit[1][1])
            return
        w, h = self.mumu.get_screen_size(serial)
        try:
            xml = self.mumu.dump_ui_xml(serial, timeout=5, retries=1, compressed=False)
            pt = _find_bottom_tab_point(xml, which, w, h)
            if pt:
                self.mumu.adb_tap(serial, pt[0], pt[1])
                return
        except Exception:
            pass
        fb = self.ui.selectors.fallback_ratio(key)
        if fb:
            self.ui.tap_ratio(serial, fb[0], fb[1])
            return
        raise MuMuError(f"Không tìm thấy tab '{which}' và thiếu fallback_ratio '{key}'.")

    def _tap_profile_menu_button(self, serial: str, timeout: float = 5.0) -> None:
        """
        Locate and tap the '...' settings icon on ProfileScreen.
        Matches the rightmost square clickable ViewGroup with empty content-desc
        so it works BOTH on the full header (y~566) AND sticky scrolled header (y~103)
        without accidentally clicking tabs like 'Business'.
        """
        w, h = self.mumu.get_screen_size(serial)
        cfg = self.ui.selectors.region("profile_settings_icon")
        min_x = int(round(w * float(cfg.get("min_x_ratio", 0.78))))
        max_y = int(round(h * float(cfg.get("max_y_ratio", 0.45))))
        min_sz = int(cfg.get("min_size_px", 20))
        max_bw = int(round(w * float(cfg.get("max_w_ratio", 0.14))))
        max_bh = int(round(h * float(cfg.get("max_h_ratio", 0.08))))

        poll_s = max(0.05, float(self.perf.get("poll_interval", 0.25)))
        deadline = time.monotonic() + max(0.5, float(timeout))
        max_polls = max(4, int(float(timeout) / poll_s) + 8)
        polls = 0
        while time.monotonic() < deadline and polls < max_polls:
            polls += 1
            try:
                xml = self.mumu.dump_ui_xml(serial, timeout=5, retries=1, compressed=False)
                root = _parse_xml(xml)
                if root is not None:
                    icons: list[tuple[int, int]] = []
                    for node in root.iter("node"):
                        if node.attrib.get("clickable") != "true":
                            continue
                        if (node.attrib.get("content-desc") or "").strip():
                            continue
                        if (node.attrib.get("text") or "").strip():
                            continue
                        rect = _parse_rect(node.attrib.get("bounds", ""))
                        if not rect:
                            continue
                        bw, bh = rect[2] - rect[0], rect[3] - rect[1]
                        cx, cy = _center(rect)
                        if cx >= min_x and cy <= max_y and min_sz <= bw <= max_bw and min_sz <= bh <= max_bh:
                            icons.append((cx, cy))
                    if icons:
                        icons.sort(key=lambda pt: pt[0], reverse=True)
                        self.mumu.adb_tap(serial, icons[0][0], icons[0][1])
                        return
            except Exception:
                pass
            time.sleep(float(self.perf.get("poll_interval", 0.25)))
        raise MuMuError("Không tìm thấy nút menu cài đặt ('...') trên trang Hồ sơ.")

    def _dismiss_popups(self, serial: str) -> bool:
        """Dismiss any VBAP overlay ('Bỏ qua', 'Đóng') or system permission dialog via real XML selectors."""
        labels = self.ui.selectors.popup_labels()
        specs = [{"description": lbl, "clickable": True, "enabled": True} for lbl in labels] + [
            {"text": lbl} for lbl in labels
        ]
        hit = self.ui.find_element(serial, specs, timeout=0.0)
        if hit is not None:
            self.mumu.adb_tap(serial, hit[1][0], hit[1][1])
            time.sleep(float(self.perf.get("action_delay", 0.25)))
            return True
        return False

    def _check_and_tap_overlay(self, serial: str) -> str | None:
        """Check real XML selectors for 'Hoàn thiện hồ sơ' ('Bỏ qua') and 'Chúc mừng!' ('Đóng') — zero screencap."""
        for key, kind in (
            ("overlay.complete_profile_skip", "complete_profile"),
            ("overlay.task_complete_dismiss", "task_complete"),
        ):
            hit = self.ui.find_element(serial, key, timeout=0.0)
            if hit is not None:
                self.mumu.adb_tap(serial, hit[1][0], hit[1][1])
                time.sleep(float(self.perf.get("action_delay", 0.25)))
                return kind
        return None

    def dismiss_overlay_popups(
        self,
        serial: str,
        max_wait: float = 2.8,
        stop_check: Callable[[], bool] | None = None,
    ) -> list[str]:
        """Pure selector-based popup dismissal (strictly bounded by hard_deadline + max_polls, never loops endlessly)."""
        dismissed: list[str] = []
        poll_s = max(0.05, float(self.perf.get("poll_interval", 0.25)))
        wait_s = max(0.2, float(max_wait))
        deadline = time.monotonic() + wait_s
        hard_deadline = time.monotonic() + wait_s + 2.5
        max_polls = max(6, int((wait_s + 2.5) / poll_s) + 8)
        polls = 0
        while time.monotonic() < min(deadline, hard_deadline) and polls < max_polls:
            polls += 1
            if stop_check and stop_check():
                break
            kind = self._check_and_tap_overlay(serial)
            if kind:
                dismissed.append(kind)
                if len(dismissed) >= 4:
                    break
                deadline = min(hard_deadline, max(deadline, time.monotonic() + 0.6))
                continue
            time.sleep(poll_s)
        return dismissed

    def complete_display_name_onboarding(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        stop_check: Callable[[], bool] | None = None,
    ) -> str:
        """
        Handle brand-new account post-OTP onboarding:
        UpdateDisplayNameScreen -> enter display_name into 'newDisplayName' -> tap 'Tiếp tục' ->
        wait for NewsfeedScreen -> dismiss 'Hoàn thiện hồ sơ của bạn' via selector / ratio fallback.
        Skips cleanly if the account is already past this screen.
        """
        serial = inst.serial
        act = _activity_name(self.mumu.get_current_focus(serial))
        parts: list[str] = []

        if act == "UpdateDisplayNameScreen":
            name = (cfg.display_name or "").strip() or "ngochuong"
            in_res = self.ui.input_text_safe(
                inst,
                "onboarding.display_name",
                name,
                input_mode="unicode",
                clear_first=False,
                timeout=5.0,
                allow_ratio_fallback=False,
                hide_keyboard=True,
            )
            if not in_res.ok:
                raise MuMuError(in_res.message or "Không tìm thấy ô nhập tên ('newDisplayName') trên UpdateDisplayNameScreen.")
            next_res = self.ui.smart_click(
                inst,
                "onboarding.continue",
                timeout=5.0,
                allow_hide_keyboard=True,
                expect_gone=True,
                verify_timeout=1.5,
                stop_check=stop_check,
            )
            if not next_res.ok:
                raise MuMuError(next_res.message or "Không tìm thấy nút 'Tiếp tục' trên UpdateDisplayNameScreen.")
            parts.append(f"Đặt tên='{name}' → Tiếp tục")

            # Wait for NewsfeedScreen transition after submitting display name; overlay poll starts immediately
            self._wait_for_activity(serial, ("NewsfeedScreen", "ProfileScreen"), timeout=10.0, stop_check=stop_check)

        # Wait cleanly for 'Hoàn thiện hồ sơ của bạn' popup (smart poll exits immediately when handled)
        ov_wait = float(self.perf.get("overlay_wait_after_name", 2.5)) if parts else min(1.0, float(self.perf.get("overlay_wait_after_task", 2.0)))
        dismissed = self.dismiss_overlay_popups(serial, max_wait=ov_wait, stop_check=stop_check)
        if dismissed:
            for _ in range(2):
                if self._check_and_tap_overlay(serial):
                    continue
                break
            parts.append(f"Bỏ qua popup ({', '.join(dismissed)})")
        return " | ".join(parts) if parts else "Đã qua bước đặt tên"

    def _wait_for_activity(
        self,
        serial: str,
        targets: tuple[str, ...],
        timeout: float = 10.0,
        stop_check: Callable[[], bool] | None = None,
    ) -> str:
        return self.ui.wait_screen_ready(serial, targets, timeout=timeout, stop_check=stop_check)

    def _wait_for_label(
        self,
        serial: str,
        labels: tuple[str, ...],
        *,
        timeout: float = 10.0,
        require_clickable: bool = False,
        exact: bool = True,
        min_y: int = 0,
        max_y: int | None = None,
        stop_check: Callable[[], bool] | None = None,
    ) -> tuple[tuple[int, int], str, str] | None:
        poll_s = max(0.05, float(self.perf.get("poll_interval", 0.25)))
        deadline = time.monotonic() + max(0.2, float(timeout))
        max_polls = max(4, int(float(timeout) / poll_s) + 8)
        polls = 0
        while time.monotonic() < deadline and polls < max_polls:
            polls += 1
            if stop_check and stop_check():
                return None
            try:
                xml = self.mumu.dump_ui_xml(serial, timeout=6)
                found = _find_node_by_labels(
                    xml,
                    labels,
                    exact=exact,
                    require_clickable=require_clickable,
                    min_y=min_y,
                    max_y=max_y,
                )
                if found:
                    return found[0], found[1], xml
            except Exception:
                pass
            time.sleep(float(self.perf.get("poll_interval", 0.25)))
        return None

    def _goto_profile_screen(
        self,
        inst: MuMuInstance,
        stop_check: Callable[[], bool] | None = None,
    ) -> bool:
        serial = inst.serial
        wait_t = min(3.5, float(self.perf.get("step_timeout", 12.0)))
        for _ in range(4):
            if stop_check and stop_check():
                return False
            act = _activity_name(self.mumu.get_current_focus(serial))
            if act == "ProfileScreen":
                return True
            if act in ("ProfileSettingScreen", "EditProfileScreen", "PostDetailScreen", "UserProfileScreen", "SearchScreen"):
                self._tap_back_button(serial)
                self.ui.wait_screen_ready(
                    serial,
                    ("ProfileScreen", "ProfileSettingScreen", "NewsfeedScreen"),
                    timeout=wait_t,
                    stop_check=stop_check,
                )
                continue
            if act == "NewsfeedScreen":
                if self._check_and_tap_overlay(serial):
                    continue
                self._tap_bottom_tab(serial, "profile")
                self.ui.wait_screen_ready(serial, ("ProfileScreen",), timeout=wait_t, stop_check=stop_check)
                continue
            if not self._dismiss_popups(serial):
                time.sleep(float(self.perf.get("poll_interval", 0.25)))
        return _activity_name(self.mumu.get_current_focus(serial)) == "ProfileScreen"

    def change_avatar(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        stop_check: Callable[[], bool] | None = None,
    ) -> str:
        serial = inst.serial
        if not self._goto_profile_screen(inst, stop_check=stop_check):
            raise MuMuError("Không vào được trang Hồ sơ (ProfileScreen) để đổi ảnh đại diện.")

        # 1. Tap 'Đổi ảnh đại diện' by real XML selector (scroll top once if needed)
        poll_s = float(self.perf.get("poll_interval", 0.25))
        act_delay = float(self.perf.get("action_delay", 0.25))
        btn_avt = self._wait_for_label(serial, ("Đổi ảnh đại diện",), timeout=6.0, stop_check=stop_check)
        if not btn_avt:
            w, h = self.mumu.get_screen_size(serial)
            self.mumu.adb_swipe(serial, w // 2, int(h * 0.30), w // 2, int(h * 0.80), 250)
            time.sleep(act_delay)
            btn_avt = self._wait_for_label(serial, ("Đổi ảnh đại diện",), timeout=6.0, stop_check=stop_check)
        if not btn_avt:
            raise MuMuError("Không tìm thấy nút 'Đổi ảnh đại diện' trên trang Hồ sơ.")
        self.mumu.adb_tap(serial, btn_avt[0][0], btn_avt[0][1])
        time.sleep(act_delay)

        # 2. Tap 'Mở thư viện'
        btn_gal = self._wait_for_label(serial, ("Mở thư viện",), timeout=6.0, stop_check=stop_check)
        if not btn_gal:
            raise MuMuError("Không thấy nút 'Mở thư viện' khi đổi avatar.")
        self.mumu.adb_tap(serial, btn_gal[0][0], btn_gal[0][1])

        # 3. Wait for gallery grid & select a photo tile
        w, h = self.mumu.get_screen_size(serial)
        gal_cfg = self.ui.selectors.region("gallery_tile")
        deadline = time.monotonic() + 8.0
        max_gal_polls = max(6, int(8.0 / max(0.05, poll_s)) + 6)
        gal_polls = 0
        tiles: list[tuple[int, int]] = []
        while time.monotonic() < deadline and gal_polls < max_gal_polls and not tiles:
            gal_polls += 1
            if stop_check and stop_check():
                return "Đã dừng đổi avatar"
            try:
                gal_xml = self.mumu.dump_ui_xml(serial, timeout=6)
                tiles = _find_gallery_tiles(gal_xml, w, h, gal_cfg)
            except Exception:
                pass
            if not tiles:
                time.sleep(poll_s)

        if not tiles:
            # Handle runtime storage permission dialog if first time
            if self._dismiss_popups(serial):
                time.sleep(max(0.5, act_delay * 2.0))
                gal_xml = self._safe_dump(serial)
                tiles = _find_gallery_tiles(gal_xml, w, h, gal_cfg)
        if not tiles:
            raise MuMuError("Không tải được lưới ảnh trong thư viện VBAP.")

        if cfg.randomize_avatar:
            pick_pt = random.choice(tiles)
            pick_desc = "ngẫu nhiên"
        else:
            idx = max(0, min(cfg.avatar_tile_index, len(tiles) - 1))
            pick_pt = tiles[idx]
            pick_desc = f"ảnh #{idx + 1}"
        self.mumu.adb_tap(serial, pick_pt[0], pick_pt[1])
        time.sleep(act_delay)

        # 4. Wait until 'Thêm' button becomes clickable, then tap
        btn_add = self._wait_for_label(
            serial,
            ("Thêm",),
            timeout=6.0,
            require_clickable=True,
            stop_check=stop_check,
        )
        if not btn_add:
            raise MuMuError("Nút 'Thêm' chưa sáng sau khi chọn ảnh.")
        self.mumu.adb_tap(serial, btn_add[0][0], btn_add[0][1])

        # 5. Wait for crop/preview CameraScreen, locate primary upload/confirm button via live XML
        cam_act = self._wait_for_activity(serial, ("CameraScreen",), timeout=8.0, stop_check=stop_check)
        if cam_act != "CameraScreen":
            raise MuMuError(f"Không mở được màn hình cắt ảnh đại diện (đang ở: {cam_act}).")
        # Let CameraScreen finish binding the image preview handler before tapping upload ↑
        time.sleep(max(0.55, act_delay * 2.2))
        w, h = self.mumu.get_screen_size(serial)
        cam_xml = self._safe_dump(serial, retries=3, timeout=8)
        upload_pt: tuple[int, int] | None = None
        lbl_hit = _find_node_by_labels(
            cam_xml,
            ("Tải lên", "Xong", "Lưu", "Cập nhật", "Upload", "Done", "OK"),
            exact=False,
            require_clickable=True,
            min_y=int(h * 0.72),
        )
        if lbl_hit:
            upload_pt = lbl_hit[0]
        else:
            upload_pt = _find_clickable_in_rect(
                cam_xml,
                int(w * 0.25),
                int(h * 0.78),
                int(w * 0.75),
                h,
                desc_hints=("Tải lên", "Upload", "Lưu", "Xong", "Gửi"),
                prefer="center",
                target_x=w // 2,
            )
        if not upload_pt:
            raise MuMuError("Không tìm thấy nút tải ảnh đại diện (↑) trên CameraScreen.")
        self.mumu.adb_tap(serial, upload_pt[0], upload_pt[1])

        # 6. Wait for upload to finish and return to ProfileScreen (retry tap ONCE if CameraScreen ignored early tap)
        back_act = self._wait_for_activity(serial, ("ProfileScreen",), timeout=4.5, stop_check=stop_check)
        if back_act != "ProfileScreen" and not (stop_check and stop_check()):
            if back_act == "CameraScreen":
                self.mumu.adb_tap(serial, upload_pt[0], upload_pt[1])
            back_act = self._wait_for_activity(serial, ("ProfileScreen",), timeout=12.0, stop_check=stop_check)
        if back_act != "ProfileScreen":
            raise MuMuError("Chờ tải ảnh đại diện quá lâu (chưa quay lại ProfileScreen).")
        time.sleep(act_delay)
        return f"Đã đổi ảnh đại diện ({pick_desc})"

    def _goto_edit_profile(
        self,
        inst: MuMuInstance,
        stop_check: Callable[[], bool] | None = None,
    ) -> bool:
        serial = inst.serial
        wait_t = min(4.0, float(self.perf.get("step_timeout", 12.0)))
        for _ in range(5):
            if stop_check and stop_check():
                return False
            act = _activity_name(self.mumu.get_current_focus(serial))
            if act == "EditProfileScreen":
                return True
            if act == "ProfileSettingScreen":
                res = self.ui.smart_click(
                    inst,
                    "settings.personal_info",
                    timeout=5.0,
                    allow_hide_keyboard=False,
                    expect_gone=True,
                    verify_timeout=1.4,
                    stop_check=stop_check,
                )
                if not res.ok:
                    raise MuMuError("Không tìm thấy nút 'Thông tin cá nhân' trong Cài đặt.")
                self.ui.wait_screen_ready(serial, ("EditProfileScreen",), timeout=wait_t, stop_check=stop_check)
                continue
            if act == "ProfileScreen":
                self._tap_profile_menu_button(serial)
                self.ui.wait_screen_ready(serial, ("ProfileSettingScreen",), timeout=wait_t, stop_check=stop_check)
                continue
            if act == "NewsfeedScreen":
                self._tap_bottom_tab(serial, "profile")
                self.ui.wait_screen_ready(serial, ("ProfileScreen",), timeout=wait_t, stop_check=stop_check)
                continue
            if not self._dismiss_popups(serial):
                time.sleep(float(self.perf.get("poll_interval", 0.25)))
        return _activity_name(self.mumu.get_current_focus(serial)) == "EditProfileScreen"

    def _select_picker_option(
        self,
        inst: MuMuInstance,
        xml_screen: str,
        field_label: str,
        target_value: str,
        modal_title: str,
        placeholder_hint: str = "",
        stop_check: Callable[[], bool] | None = None,
        *,
        force_reselect: bool = False,
    ) -> str:
        serial = inst.serial
        _w_scr, h_scr = self.mumu.get_screen_size(serial)
        th_cfg = self.ui.selectors.region("thresholds")
        header_max_y = int(round(h_scr * float(th_cfg.get("picker_header_max_y_ratio", 0.1625))))
        option_min_y = int(round(h_scr * float(th_cfg.get("picker_option_min_y_ratio", 0.1875))))
        for attempt in range(2):
            cur_xml = xml_screen if attempt == 0 else self._safe_dump(serial)
            field = _find_edit_below_label(
                cur_xml,
                field_label,
                placeholder_hint=placeholder_hint,
                value_hint=target_value,
            )
            if not field:
                raise MuMuError(f"Không tìm thấy ô '{field_label}' trên màn hình Chỉnh sửa hồ sơ.")
            (fx, fy), cur_val = field
            if (not force_reselect) and cur_val.strip().lower() == target_value.strip().lower():
                return f"{field_label} đã đúng ({cur_val})"

            # Only treat picker modal as open when modal HEADER sits in top ratio band
            modal_title_hit = _find_node_by_labels(cur_xml, (modal_title,), exact=False, max_y=header_max_y)
            if modal_title_hit and "design_bottom_sheet" in cur_xml:
                modal_xml = cur_xml
            else:
                self.mumu.adb_tap(serial, fx, fy)
                title_hit = self._wait_for_label(
                    serial,
                    (modal_title,),
                    timeout=7.0,
                    exact=False,
                    max_y=header_max_y,
                    stop_check=stop_check,
                )
                if not title_hit:
                    if attempt == 0:
                        time.sleep(float(self.perf.get("action_delay", 0.25)))
                        continue
                    raise MuMuError(f"Không mở được danh sách '{modal_title}'.")
                modal_xml = title_hit[2]

            # Wait briefly for async API items inside picker modal to populate
            opt = _find_node_by_labels(
                modal_xml,
                (target_value,),
                exact=True,
                require_clickable=True,
                min_y=option_min_y,
            ) or _find_node_by_labels(
                modal_xml,
                (target_value,),
                exact=True,
                min_y=option_min_y,
            )
            if not opt:
                wait_hit = self._wait_for_label(
                    serial,
                    (target_value,),
                    timeout=3.5,
                    exact=True,
                    min_y=option_min_y,
                    stop_check=stop_check,
                )
                if wait_hit:
                    opt = (wait_hit[0], wait_hit[1], {})
                    modal_xml = wait_hit[2]

            if not opt:
                # Still not visible -> use search input with full Vietnamese Unicode
                search_pt = _find_search_input(modal_xml)
                if search_pt:
                    self.mumu.adb_tap(serial, search_pt[0], search_pt[1])
                    time.sleep(float(self.perf.get("poll_interval", 0.25)))
                    self.mumu.input_unicode_text(inst, target_value)
                    # NEVER call hide_keyboard_if_shown inside a VBAP bottom sheet — ESC/BACK dismisses the modal!
                    opt_hit = self._wait_for_label(
                        serial,
                        (target_value,),
                        timeout=5.0,
                        exact=False,
                        min_y=option_min_y,
                        stop_check=stop_check,
                    )
                    if opt_hit:
                        opt = (opt_hit[0], opt_hit[1], {})

            if not opt:
                raise MuMuError(f"Không tìm thấy mục '{target_value}' trong '{modal_title}'.")
            self.mumu.adb_tap(serial, opt[0][0], opt[0][1])

            # Wait until modal actually closes AND verify the EditProfile field updated!
            poll_s = max(0.05, float(self.perf.get("poll_interval", 0.25)))
            deadline = time.monotonic() + 5.0
            max_polls = max(6, int(5.0 / poll_s) + 6)
            polls = 0
            while time.monotonic() < deadline and polls < max_polls:
                polls += 1
                if stop_check and stop_check():
                    break
                try:
                    after_xml = self.mumu.dump_ui_xml(serial, timeout=5, retries=1)
                    if "design_bottom_sheet" not in after_xml:
                        after_field = _find_edit_below_label(
                            after_xml,
                            field_label,
                            placeholder_hint=placeholder_hint,
                            value_hint=target_value,
                        )
                        if after_field and after_field[1].strip().lower() == target_value.strip().lower():
                            return f"{field_label}={target_value}"
                        break
                except Exception:
                    pass
                time.sleep(float(self.perf.get("poll_interval", 0.25)))

        raise MuMuError(f"Đã chọn '{target_value}' nhưng ô '{field_label}' chưa cập nhật trên hồ sơ.")

    def _scroll_to_edit_field(
        self,
        serial: str,
        field_label: str,
        placeholder_hint: str,
        value_hint: str,
        *,
        below_hints: tuple[str, ...] = (),
    ) -> str:
        """Scroll EditProfileScreen UP or DOWN intelligently until the target field is visible."""
        w, h = self.mumu.get_screen_size(serial)
        for _ in range(5):
            xml = self._safe_dump(serial)
            if _find_edit_below_label(xml, field_label, placeholder_hint=placeholder_hint, value_hint=value_hint):
                return xml
            # If labels that sit BELOW target are already visible at top, we overshot -> scroll UP
            low_xml = xml.lower()
            if below_hints and any(bh.lower() in low_xml for bh in below_hints) and "ngày sinh" not in low_xml:
                self.mumu.adb_swipe(serial, w // 2, int(h * 0.35), w // 2, int(h * 0.72), 280)
            else:
                self.mumu.adb_swipe(serial, w // 2, int(h * 0.76), w // 2, int(h * 0.32), 300)
            time.sleep(float(self.perf.get("action_delay", 0.25)))
        return self._safe_dump(serial)

    def update_company_and_location(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        stop_check: Callable[[], bool] | None = None,
        *,
        force_reselect: bool = False,
    ) -> str:
        serial = inst.serial
        if not self._goto_edit_profile(inst, stop_check=stop_check):
            raise MuMuError("Không mở được màn hình 'Chỉnh sửa hồ sơ' (EditProfileScreen).")

        # If a picker modal was left open from a previous attempt, close it via Back first
        cur0 = self._safe_dump(serial)
        if "design_bottom_sheet" in cur0 and ("Chọn doanh nghiệp" in cur0 or "Chọn địa danh" in cur0):
            self.mumu._adb(["shell", "input", "keyevent", "4"], serial=serial)
            time.sleep(float(self.perf.get("action_delay", 0.25)))

        notes: list[str] = []
        ep_xml = cur0

        if cfg.company.strip():
            ep_xml = self._scroll_to_edit_field(
                serial,
                "Doanh nghiệp",
                "Chọn doanh nghiệp",
                cfg.company.strip(),
                below_hints=("Địa danh", "Email", "Website", "Giới tính"),
            )
            notes.append(
                self._select_picker_option(
                    inst,
                    ep_xml,
                    field_label="Doanh nghiệp",
                    target_value=cfg.company.strip(),
                    modal_title="Chọn doanh nghiệp",
                    placeholder_hint="Chọn doanh nghiệp",
                    stop_check=stop_check,
                    force_reselect=force_reselect,
                )
            )

        if cfg.location.strip():
            ep_xml = self._scroll_to_edit_field(
                serial,
                "Địa danh",
                "Chọn địa danh",
                cfg.location.strip(),
                below_hints=("Giới tính", "Số điện thoại"),
            )
            notes.append(
                self._select_picker_option(
                    inst,
                    ep_xml,
                    field_label="Địa danh",
                    target_value=cfg.location.strip(),
                    modal_title="Chọn địa danh",
                    placeholder_hint="Chọn địa danh",
                    stop_check=stop_check,
                    force_reselect=force_reselect,
                )
            )

        ep_xml = self._safe_dump(serial)

        if cfg.save_profile:
            _w_ep, h_ep = self.mumu.get_screen_size(serial)
            save_btn = _find_node_by_labels(ep_xml, ("Lưu",), exact=True, max_y=int(round(h_ep * 0.1125)))
            if save_btn:
                self.mumu.adb_tap(serial, save_btn[0][0], save_btn[0][1])
                after_act = self._wait_for_activity(
                    serial,
                    ("ProfileSettingScreen", "ProfileScreen"),
                    timeout=10.0,
                    stop_check=stop_check,
                )
                if after_act in ("ProfileSettingScreen", "ProfileScreen"):
                    notes.append("Đã Lưu hồ sơ")
                    # Dismiss 'Chúc mừng! Điền đầy đủ thông tin (+10 bắp)' gray cancel button (450, 1515)
                    dismissed = self.dismiss_overlay_popups(serial, max_wait=2.5, stop_check=stop_check)
                    if dismissed:
                        notes.append(f"Bỏ qua popup ({', '.join(dismissed)})")
                else:
                    notes.append("Đã bấm Lưu (kiểm tra lỗi nếu còn trên form)")
            else:
                notes.append("Không có thay đổi mới (nút Lưu ẩn)")
                if _activity_name(self.mumu.get_current_focus(serial)) == "EditProfileScreen":
                    self._tap_back_button(serial)
                    self._wait_for_activity(serial, ("ProfileSettingScreen", "ProfileScreen"), timeout=4.0, stop_check=stop_check)

        return " | ".join(notes) if notes else "Không có trường cần cập nhật"

    def _goto_newsfeed(
        self,
        inst: MuMuInstance,
        stop_check: Callable[[], bool] | None = None,
    ) -> bool:
        serial = inst.serial
        wait_t = min(3.5, float(self.perf.get("step_timeout", 12.0)))
        poll_s = float(self.perf.get("poll_interval", 0.25))
        for _ in range(5):
            if stop_check and stop_check():
                return False
            act = _activity_name(self.mumu.get_current_focus(serial))
            if act == "NewsfeedScreen":
                return True
            if act in ("ProfileSettingScreen", "EditProfileScreen", "PostDetailScreen", "UserProfileScreen", "SearchScreen"):
                self._tap_back_button(serial)
                self.ui.wait_screen_ready(serial, ("NewsfeedScreen", "ProfileScreen"), timeout=wait_t, stop_check=stop_check)
                continue
            if act == "ProfileScreen":
                self._tap_bottom_tab(serial, "home")
                self.ui.wait_screen_ready(serial, ("NewsfeedScreen",), timeout=wait_t, stop_check=stop_check)
                continue
            if not self._dismiss_popups(serial):
                time.sleep(poll_s)
        return _activity_name(self.mumu.get_current_focus(serial)) == "NewsfeedScreen"

    def _inspect_composer_edit_node(
        self,
        xml_text: str,
        screen_h: int,
    ) -> tuple[tuple[int, int, int, int] | None, tuple[int, int] | None, bool, str]:
        """Return `(bounds, center_pt, is_focused, text)` for the composer's primary EditText."""
        root = _parse_xml(xml_text)
        if root is None:
            return None, None, False, ""
        min_y = int(round(screen_h * 0.10))
        max_y = int(round(screen_h * 0.78))
        candidates: list[tuple[int, tuple[int, int, int, int], bool, str]] = []
        for node in root.iter("node"):
            if "EditText" not in node.attrib.get("class", ""):
                continue
            if node.attrib.get("enabled", "true") != "true":
                continue
            rect = _parse_rect(node.attrib.get("bounds", ""))
            if not rect:
                continue
            cx, cy = _center(rect)
            if min_y <= cy <= max_y:
                area = (rect[2] - rect[0]) * (rect[3] - rect[1])
                foc = node.attrib.get("focused") == "true"
                txt = (node.attrib.get("text") or "").strip()
                candidates.append((area, rect, foc, txt))
        if not candidates:
            return None, None, False, ""
        candidates.sort(key=lambda it: it[0], reverse=True)
        _area, best_rect, best_foc, best_txt = candidates[0]
        return best_rect, _center(best_rect), best_foc, best_txt

    def _clear_composer_edit_box(
        self,
        inst: MuMuInstance,
        cur_text: str,
        placeholders: tuple[str, ...],
    ) -> None:
        """Clear existing non-placeholder text from focused composer EditText (Select-All + Delete)."""
        norm = (cur_text or "").strip()
        if not norm or norm.lower() in placeholders:
            return
        serial = inst.serial
        dev = self.mumu.get_u2_device(serial)
        if dev is not None:
            try:
                with self.mumu._get_serial_lock(serial):
                    el = dev(className="android.widget.EditText")
                    if el.exists:
                        el.set_text("")
                        return
            except Exception:
                pass
        if hasattr(self.mumu, "_adb"):
            try:
                self.mumu._adb(["shell", "am", "broadcast", "-a", "ADB_KEYBOARD_CLEAR_TEXT"], serial=serial, timeout=4)
            except Exception:
                pass
            try:
                # Ctrl+A (META_CTRL_ON=4096 + KEYCODE_A=29) + KEYCODE_DEL (67)
                self.mumu._adb(["shell", "input", "keyevent", "--meta", "4096", "29"], serial=serial, timeout=4)
                self.mumu._adb(["shell", "input", "keyevent", "67"], serial=serial, timeout=4)
            except Exception:
                if hasattr(self.mumu, "clear_focused_input"):
                    try:
                        self.mumu.clear_focused_input(serial)
                    except Exception:
                        pass

    def _verify_pasted_composer_text(
        self,
        serial: str,
        expected_text: str,
        screen_h: int,
        wait_budget: float,
        stop_check: Callable[[], bool] | None = None,
    ) -> tuple[bool, str, bool]:
        """
        Strictly verify pasted content landed in composer EditText (never blind-guesses):
        Requires non-placeholder text containing `#vbap` (or `publish_enabled=True` with `#vbap` in XML).
        Returns `(verified, observed_text, publish_enabled)`.
        """
        poll_s = max(0.05, float(self.perf.get("poll_interval", 0.25)))
        placeholders = ("nhập nội dung....", "nhập nội dung...", "nhập nội dung")
        budget = max(0.15, float(wait_budget))
        deadline = time.monotonic() + budget
        max_polls = max(2, int(budget / poll_s) + 5)
        polls = 0
        last_txt = ""
        last_pub_en = False

        while polls < max_polls and (polls == 0 or time.monotonic() < deadline):
            polls += 1
            if stop_check and stop_check():
                return False, last_txt, last_pub_en
            try:
                v_xml = self.mumu.dump_ui_xml(serial, timeout=4, retries=1, compressed=False)
                v_st = _inspect_composer_xml(v_xml, expected_text, screen_h)
                _rect, _pt, _foc, cur_txt = self._inspect_composer_edit_node(v_xml, screen_h)
                last_txt = cur_txt
                last_pub_en = bool(v_st.get("publish_enabled"))
                low_cur = cur_txt.strip().lower()
                has_hashtag = "#vbap" in low_cur or ("#vbap" in (v_xml or "").lower() and bool(v_st.get("has_text")))
                is_real_text = bool(low_cur) and (low_cur not in placeholders) and bool(v_st.get("has_text"))
                if (is_real_text and has_hashtag) or (last_pub_en and "#vbap" in (v_xml or "").lower()):
                    return True, cur_txt, last_pub_en
            except Exception:
                pass
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            time.sleep(min(poll_s, rem))
        return False, last_txt, last_pub_en

    def safe_paste_post_content(
        self,
        inst: MuMuInstance,
        post_text: str,
        *,
        max_refocus_retries: int = 1,
        tier_timeout: float | None = None,
        step_deadline: float | None = None,
        stop_check: Callable[[], bool] | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> PasteResult:
        """
        3-tier resilient Vietnamese UTF-8 post content injector with live XML verification & hard <=8s tier caps:
          - Prep: `smart_click('post.content_input')` -> verify `focused='true'` (fallback `adb tap` center) -> clear old text.
          - Tier 1 (`<=8s`): `ADBKeyboard` Base64 (`com.android.adbkeyboard/.AdbIME` via `ADB_INPUT_B64` or
            `com.github.uiautomator/.AdbKeyboard` via `ADB_KEYBOARD_INPUT_TEXT`).
          - Tier 2 (`<=8s`): Android Clipboard (`d.set_clipboard(text)`) -> wait `0.3s` -> `KEYCODE_PASTE` (`279`).
          - Tier 3 (`<=8s`): UI `element.set_text(text)` / Long-press `700ms` + tap `'Dán'`/`'Paste'`.
          - Verification: Re-reads live EditText `text` (must contain `#vbap` & body / or `'Đăng'` `enabled='true'` + `#vbap`).
          - If all 3 tiers empty -> hides keyboard safely, refocuses & retries at most `1` more time; if still empty ->
            captures PNG + XML into `logs/debug_paste/` and returns cleanly without hanging.
        """
        t0 = time.perf_counter()
        final_text = ensure_vbap_hashtag(post_text)
        if not final_text:
            return PasteResult(ok=False, tier_used=0, method="empty", message="Nội dung bài đăng rỗng")

        serial = inst.serial
        _w, h = self.mumu.get_screen_size(serial)
        poll_s = max(0.05, float(self.perf.get("poll_interval", 0.25)))
        act_delay = max(0.05, float(self.perf.get("action_delay", 0.25)))
        per_tier_max = min(8.0, max(1.0, float(tier_timeout or self.settings.get("paste_tier_timeout", 8.0))))
        placeholders = ("nhập nội dung....", "nhập nội dung...", "nhập nội dung")

        def _emit(msg: str) -> None:
            logger.info("[%s] %s", inst.name, msg)
            if on_log is not None:
                try:
                    on_log(msg)
                except Exception:
                    pass

        def _rem_tier(t_deadline: float) -> float:
            if step_deadline is not None:
                return min(t_deadline, step_deadline) - time.monotonic()
            return t_deadline - time.monotonic()

        total_rounds = 1 + max(0, int(max_refocus_retries))
        last_obs_txt = ""

        for round_idx in range(total_rounds):
            if stop_check and stop_check():
                return PasteResult(ok=False, tier_used=0, method="stopped", message="Đã dừng trước khi dán bài viết")
            if step_deadline is not None and time.monotonic() >= step_deadline:
                break

            # 1. Focus composer EditText via smart_click() & verify focused="true"
            click_res = self.ui.smart_click(
                inst,
                "post.content_input",
                timeout=2.5,
                settle_delay=0.1,
                allow_hide_keyboard=False,
                capture_on_error=False,
                stop_check=stop_check,
            )
            cur_xml = self._safe_dump(serial, retries=2, timeout=5)
            bounds, edit_pt, is_focused, cur_txt = self._inspect_composer_edit_node(cur_xml, h)
            if edit_pt is None and click_res.point is not None:
                edit_pt = click_res.point
            if edit_pt is None:
                edit_pt = _find_edit_box(cur_xml, min_y=int(h * 0.10), max_y=int(h * 0.78))
            if edit_pt is None:
                arts = self._save_debug_artifacts(
                    serial,
                    inst.name,
                    "missing_post_editbox",
                    debug_dir=self._resolve_repo_dir("debug_paste_dir", "logs/debug_paste"),
                    error_message="Không tìm thấy ô nhập nội dung trong khung 'Bài viết mới'.",
                )
                return PasteResult(
                    ok=False,
                    tier_used=0,
                    method="missing_input",
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    debug_artifacts=arts,
                    message="Không tìm thấy ô nhập nội dung trong khung 'Bài viết mới'.",
                )

            if not is_focused:
                self.mumu.adb_tap(serial, edit_pt[0], edit_pt[1])
                time.sleep(poll_s)
                try:
                    cur_xml = self.mumu.dump_ui_xml(serial, timeout=4, retries=1, compressed=False)
                    _b2, pt2, _foc2, cur_txt = self._inspect_composer_edit_node(cur_xml, h)
                    if pt2 is not None:
                        edit_pt = pt2
                except Exception:
                    pass

            # Clear stale non-placeholder content before pasting
            self._clear_composer_edit_box(inst, cur_txt, placeholders)

            # ----------------------------------------------------------
            # TIER 1: ADBKeyboard Base64 (<= 8s hard deadline)
            # ----------------------------------------------------------
            t1_deadline = time.monotonic() + per_tier_max
            _emit(f"[PASTE Tầng 1/3] (Vòng {round_idx + 1}/{total_rounds}) ADBKeyboard Base64 UTF-8...")
            t1_dispatched = False
            if hasattr(self.mumu, "_adb") and _rem_tier(t1_deadline) > 0.5:
                try:
                    b64 = base64.b64encode(final_text.encode("utf-8")).decode("ascii")
                    adb_t = lambda: max(2, min(6, int(_rem_tier(t1_deadline)) + 1))
                    ime_list = self.mumu._adb(["shell", "ime", "list", "-a"], serial=serial, timeout=adb_t())
                    cur_ime = self.mumu._adb(
                        ["shell", "settings", "get", "secure", "default_input_method"],
                        serial=serial,
                        timeout=adb_t(),
                    ).strip()

                    target_ime = ""
                    bcast_action = ""
                    bcast_key = ""
                    if "com.android.adbkeyboard/.AdbIME" in ime_list:
                        target_ime = "com.android.adbkeyboard/.AdbIME"
                        bcast_action = "ADB_INPUT_B64"
                        bcast_key = "msg"
                    else:
                        if "com.github.uiautomator/.AdbKeyboard" not in ime_list and _rem_tier(t1_deadline) > 2.5:
                            dev_u2 = self.mumu.get_u2_device(serial)
                            if dev_u2 is not None and hasattr(dev_u2, "set_input_ime"):
                                try:
                                    with self.mumu._get_serial_lock(serial):
                                        dev_u2.set_input_ime(True)
                                    ime_list = self.mumu._adb(["shell", "ime", "list", "-a"], serial=serial, timeout=adb_t())
                                except Exception:
                                    pass
                        if "com.github.uiautomator/.AdbKeyboard" in ime_list:
                            target_ime = "com.github.uiautomator/.AdbKeyboard"
                            bcast_action = "ADB_KEYBOARD_INPUT_TEXT"
                            bcast_key = "text"

                    if target_ime and _rem_tier(t1_deadline) > 0.4:
                        if cur_ime != target_ime:
                            self.mumu._adb(["shell", "ime", "enable", target_ime], serial=serial, timeout=adb_t())
                            self.mumu._adb(["shell", "ime", "set", target_ime], serial=serial, timeout=adb_t())
                            # Re-tap EditText so Android binds the newly activated InputMethodService immediately
                            self.mumu.adb_tap(serial, edit_pt[0], edit_pt[1])
                            time.sleep(min(0.25, max(0.05, _rem_tier(t1_deadline))))
                        b_out = self.mumu._adb(
                            ["shell", "am", "broadcast", "-a", bcast_action, "--es", bcast_key, b64],
                            serial=serial,
                            timeout=adb_t(),
                        )
                        t1_dispatched = ("Broadcast completed" in b_out) or ("result=-1" in b_out)
                except Exception as exc_t1:
                    _emit(f"[PASTE Tầng 1/3] Cảnh báo ADBKeyboard: {exc_t1}")

            if t1_dispatched and _rem_tier(t1_deadline) > 0.1:
                ok1, obs1, pub1 = self._verify_pasted_composer_text(
                    serial,
                    final_text,
                    h,
                    wait_budget=min(2.2, max(0.3, _rem_tier(t1_deadline))),
                    stop_check=stop_check,
                )
                last_obs_txt = obs1
                if ok1:
                    _emit(f"[PASTE Tầng 1/3] THÀNH CÔNG (len={len(obs1)}, #vbap=True, Đăng_enabled={pub1})")
                    return PasteResult(
                        ok=True,
                        tier_used=1,
                        method="tier1_adbkeyboard_b64",
                        verified_text=obs1,
                        has_vbap=True,
                        publish_enabled=pub1,
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        message="Đã dán nội dung qua Tầng 1 (ADBKeyboard Base64)",
                    )

            # ----------------------------------------------------------
            # TIER 2: Clipboard + KEYCODE_PASTE (279) (<= 8s hard deadline)
            # ----------------------------------------------------------
            t2_deadline = time.monotonic() + per_tier_max
            _emit(f"[PASTE Tầng 2/3] (Vòng {round_idx + 1}/{total_rounds}) Clipboard + KEYCODE_PASTE (279)...")
            t2_dispatched = False
            if _rem_tier(t2_deadline) > 0.5 and hasattr(self.mumu, "_adb"):
                try:
                    self.mumu.adb_tap(serial, edit_pt[0], edit_pt[1])
                    dev_u2 = self.mumu.get_u2_device(serial)
                    clip_ok = False
                    if dev_u2 is not None and hasattr(dev_u2, "set_clipboard"):
                        with self.mumu._get_serial_lock(serial):
                            dev_u2.set_clipboard(final_text)
                        clip_ok = True
                    if clip_ok:
                        time.sleep(0.3)
                        adb_t2 = max(2, min(6, int(_rem_tier(t2_deadline)) + 1))
                        self.mumu._adb(["shell", "input", "keyevent", "279"], serial=serial, timeout=adb_t2)
                        t2_dispatched = True
                except Exception as exc_t2:
                    _emit(f"[PASTE Tầng 2/3] Cảnh báo Clipboard/Paste: {exc_t2}")

            if t2_dispatched and _rem_tier(t2_deadline) > 0.1:
                ok2, obs2, pub2 = self._verify_pasted_composer_text(
                    serial,
                    final_text,
                    h,
                    wait_budget=min(2.2, max(0.3, _rem_tier(t2_deadline))),
                    stop_check=stop_check,
                )
                last_obs_txt = obs2
                if ok2:
                    _emit(f"[PASTE Tầng 2/3] THÀNH CÔNG (len={len(obs2)}, #vbap=True, Đăng_enabled={pub2})")
                    return PasteResult(
                        ok=True,
                        tier_used=2,
                        method="tier2_clipboard_keyevent_279",
                        verified_text=obs2,
                        has_vbap=True,
                        publish_enabled=pub2,
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        message="Đã dán nội dung qua Tầng 2 (Clipboard + KEYCODE_PASTE 279)",
                    )

            # ----------------------------------------------------------
            # TIER 3: UI set_text() / Long-press Paste (700ms) (<= 8s hard deadline)
            # ----------------------------------------------------------
            t3_deadline = time.monotonic() + per_tier_max
            _emit(f"[PASTE Tầng 3/3] (Vòng {round_idx + 1}/{total_rounds}) UI set_text / Long-press Dán...")
            dev_u2 = self.mumu.get_u2_device(serial)
            if dev_u2 is not None and _rem_tier(t3_deadline) > 0.4:
                try:
                    with self.mumu._get_serial_lock(serial):
                        el_u2 = dev_u2(className="android.widget.EditText")
                        if el_u2.exists:
                            el_u2.set_text(final_text)
                    ok3a, obs3a, pub3a = self._verify_pasted_composer_text(
                        serial,
                        final_text,
                        h,
                        wait_budget=min(2.0, max(0.3, _rem_tier(t3_deadline))),
                        stop_check=stop_check,
                    )
                    last_obs_txt = obs3a
                    if ok3a:
                        _emit(f"[PASTE Tầng 3/3] THÀNH CÔNG qua set_text (len={len(obs3a)}, #vbap=True)")
                        return PasteResult(
                            ok=True,
                            tier_used=3,
                            method="tier3_u2_set_text",
                            verified_text=obs3a,
                            has_vbap=True,
                            publish_enabled=pub3a,
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                            message="Đã dán nội dung qua Tầng 3 (UI element.set_text)",
                        )
                except Exception as exc_t3a:
                    _emit(f"[PASTE Tầng 3/3] Cảnh báo set_text: {exc_t3a}")

            # Sub-tier 3b: Long-press center bounds (700ms) -> tap floating 'Dán' / 'Paste'
            if hasattr(self.mumu, "adb_swipe") and _rem_tier(t3_deadline) > 0.8:
                try:
                    if dev_u2 is not None and hasattr(dev_u2, "set_clipboard"):
                        with self.mumu._get_serial_lock(serial):
                            dev_u2.set_clipboard(final_text)
                    self.mumu.adb_swipe(serial, edit_pt[0], edit_pt[1], edit_pt[0], edit_pt[1], 700)
                    time.sleep(min(0.35, act_delay * 1.4))
                    paste_hit = self.ui.find_element(
                        serial,
                        [
                            {"text": "Dán"},
                            {"text": "Paste"},
                            {"description": "Dán"},
                            {"description": "Paste"},
                        ],
                        timeout=1.2,
                        stop_check=stop_check,
                    )
                    if paste_hit is not None:
                        self.mumu.adb_tap(serial, paste_hit[1][0], paste_hit[1][1])
                    else:
                        p_xml = self.mumu.dump_ui_xml(serial, timeout=4, retries=1, compressed=False)
                        lbl_p = _find_node_by_labels(p_xml, ("Dán", "Paste"), exact=False)
                        if lbl_p is not None:
                            self.mumu.adb_tap(serial, lbl_p[0][0], lbl_p[0][1])
                    ok3b, obs3b, pub3b = self._verify_pasted_composer_text(
                        serial,
                        final_text,
                        h,
                        wait_budget=min(2.0, max(0.3, _rem_tier(t3_deadline))),
                        stop_check=stop_check,
                    )
                    last_obs_txt = obs3b
                    if ok3b:
                        _emit(f"[PASTE Tầng 3/3] THÀNH CÔNG qua Long-press Dán (len={len(obs3b)}, #vbap=True)")
                        return PasteResult(
                            ok=True,
                            tier_used=3,
                            method="tier3_longpress_paste",
                            verified_text=obs3b,
                            has_vbap=True,
                            publish_enabled=pub3b,
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                            message="Đã dán nội dung qua Tầng 3 (Long-press Dán/Paste)",
                        )
                except Exception as exc_t3b:
                    _emit(f"[PASTE Tầng 3/3] Cảnh báo Long-press Dán: {exc_t3b}")

            # Sub-tier 3c: Controller Unicode input fallback (also covers lightweight mocks without u2/_adb)
            if hasattr(self.mumu, "input_unicode_text") and _rem_tier(t3_deadline) > 0.3:
                try:
                    self.mumu.adb_tap(serial, edit_pt[0], edit_pt[1])
                    time.sleep(poll_s)
                    self.mumu.input_unicode_text(inst, final_text)
                    ok3c, obs3c, pub3c = self._verify_pasted_composer_text(
                        serial,
                        final_text,
                        h,
                        wait_budget=min(2.5, max(0.3, _rem_tier(t3_deadline))),
                        stop_check=stop_check,
                    )
                    last_obs_txt = obs3c
                    if ok3c:
                        _emit(f"[PASTE Tầng 3/3] THÀNH CÔNG qua input_unicode_text (len={len(obs3c)}, #vbap=True)")
                        return PasteResult(
                            ok=True,
                            tier_used=3,
                            method="tier3_unicode_fallback",
                            verified_text=obs3c,
                            has_vbap=True,
                            publish_enabled=pub3c,
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                            message="Đã dán nội dung qua Tầng 3 (input_unicode_text)",
                        )
                except Exception as exc_t3c:
                    _emit(f"[PASTE Tầng 3/3] Cảnh báo unicode fallback: {exc_t3c}")

            # Refocus retry (at most 1 time): hide IME safely WITHOUT closing composer bottom sheet!
            if round_idx + 1 < total_rounds:
                _emit("[PASTE Refocus 1/1] Vẫn rỗng sau cả 3 tầng -> ẩn bàn phím an toàn & refocus thử lại 1 lần...")
                if hasattr(self.mumu, "_adb"):
                    try:
                        self.mumu._adb(["shell", "am", "broadcast", "-a", "ADB_KEYBOARD_HIDE"], serial=serial, timeout=4)
                    except Exception:
                        pass
                try:
                    r_xml = self.mumu.dump_ui_xml(serial, timeout=4, retries=1, compressed=False)
                    r_st = _inspect_composer_xml(r_xml, final_text, h)
                    if r_st.get("header_neutral_pt"):
                        npt = r_st["header_neutral_pt"]
                        self.mumu.adb_tap(serial, npt[0], npt[1])
                except Exception:
                    pass
                time.sleep(max(0.25, act_delay))

        # Clean abort with debug screenshot + XML in logs/debug_paste/ (NEVER hangs!)
        err_msg = f"Đã thử đủ 3 tầng paste + {max_refocus_retries} lần refocus nhưng ô 'Bài viết mới' vẫn chưa có nội dung hợp lệ (#vbap)."
        _emit(f"[PASTE THẤT BẠI] {err_msg} -> lưu debug vào logs/debug_paste/")
        arts = self._save_debug_artifacts(
            serial,
            inst.name,
            "paste_post_failed",
            debug_dir=self._resolve_repo_dir("debug_paste_dir", "logs/debug_paste"),
            error_message=f"{err_msg} | observed={last_obs_txt!r}",
        )
        return PasteResult(
            ok=False,
            tier_used=3,
            method="failed",
            verified_text=last_obs_txt,
            has_vbap=False,
            publish_enabled=False,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            debug_artifacts=arts,
            message=err_msg,
        )

    def create_post(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        stop_check: Callable[[], bool] | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> str:
        """
        Create & publish a post on VBAP protected by a hard Watchdog Timeout (`post_step_timeout=45s`):
        1) Open composer bar ('Đăng gì đó để kiếm thêm bắp nào') on NewsfeedScreen.
        2) Attach gallery photo #N (default: #5) FIRST while keyboard is closed (never triggers ESC/BACK).
        3) Inject full UTF-8 Vietnamese text + `#vbap` via 3-tier `safe_paste_post_content()`.
        4) Tap 'Đăng' at safe lower bounds & verify composer closes or task-complete popup appears.
        """
        raw_post = (cfg.post_text or "").strip()
        if not raw_post:
            return "Bỏ qua đăng bài (nội dung trống)"
        post_text = ensure_vbap_hashtag(raw_post)

        serial = inst.serial
        poll_s = max(0.05, float(self.perf.get("poll_interval", 0.25)))
        act_delay = max(0.05, float(self.perf.get("action_delay", 0.25)))
        watchdog_s = max(12.0, float(self.settings.get("post_step_timeout", 45.0)))
        step_deadline = time.monotonic() + watchdog_s

        def _check_watchdog(stage: str) -> None:
            if time.monotonic() >= step_deadline:
                self._save_debug_artifacts(
                    serial,
                    inst.name,
                    f"watchdog_{stage}",
                    debug_dir=self._resolve_repo_dir("debug_paste_dir", "logs/debug_paste"),
                    error_message=f"Watchdog timeout ({watchdog_s:.0f}s) tại {stage}",
                )
                raise MuMuError(
                    f"Quá thời gian Watchdog bước Đăng bài ({watchdog_s:.0f}s) trên khung 'Bài viết mới' tại pha [{stage}]."
                )

        if not self._goto_newsfeed(inst, stop_check=stop_check):
            raise MuMuError("Không quay về được trang chủ (NewsfeedScreen) để đăng bài.")
        _check_watchdog("goto_newsfeed")

        # Dismiss any stray overlay popup before tapping composer bar
        self.dismiss_overlay_popups(
            serial,
            max_wait=min(1.2, float(self.perf.get("overlay_wait_after_task", 2.0))),
            stop_check=stop_check,
        )
        _check_watchdog("dismiss_overlay")

        # 1. Reuse 'Bài viết mới' (or gallery opened from it) if already open; else open composer bar via XML
        w, h = self.mumu.get_screen_size(serial)
        gal_cfg = self.ui.selectors.region("gallery_tile")
        composer_xml = ""
        composer_opened = False
        gallery_already_open = False
        image_already_attached = False
        text_already_filled = False
        cur0 = self._safe_dump(serial, retries=2, timeout=7)
        st0 = _inspect_composer_xml(cur0, post_text, h)
        if _find_gallery_tiles(cur0, w, h, gal_cfg) and "Gần đây" in cur0:
            gallery_already_open = True
            composer_opened = True
        elif st0["is_open"]:
            composer_xml = cur0
            composer_opened = True
            image_already_attached = bool(st0["has_image"])
            text_already_filled = bool(st0["has_text"]) and ("#vbap" in cur0.lower())
        else:
            for _attempt in range(4):
                _check_watchdog("open_composer")
                bar_hit = self._wait_for_label(
                    serial,
                    ("Đăng gì đó để kiếm thêm bắp nào", "Đăng gì đó", "kiếm thêm bắp"),
                    exact=False,
                    timeout=min(3.0, max(0.5, step_deadline - time.monotonic())),
                    stop_check=stop_check,
                )
                if not bar_hit:
                    self.mumu.adb_swipe(serial, w // 2, int(h * 0.28), w // 2, int(h * 0.85), 240)
                    time.sleep(act_delay)
                    continue
                self.mumu.adb_tap(serial, bar_hit[0][0], bar_hit[0][1])
                c_deadline = min(step_deadline, time.monotonic() + 2.2)
                max_c_polls = max(4, int(2.2 / poll_s) + 4)
                c_polls = 0
                c_xml = ""
                while time.monotonic() < c_deadline and c_polls < max_c_polls:
                    c_polls += 1
                    if stop_check and stop_check():
                        return "Đã dừng đăng bài"
                    try:
                        c_xml = self.mumu.dump_ui_xml(serial, timeout=5, retries=1)
                    except Exception:
                        c_xml = ""
                    if c_xml and ("Bài viết mới" in c_xml or "Nhập nội dung" in c_xml or _find_edit_box(c_xml, max_y=int(h * 0.78))):
                        composer_xml = c_xml
                        composer_opened = True
                        break
                    time.sleep(poll_s)
                if composer_opened:
                    break
                self._tap_back_button(serial, allow_keyevent=True)
                time.sleep(act_delay)
        if not composer_opened:
            raise MuMuError("Không mở được khung 'Bài viết mới' (không thấy nút đăng bài / ô nhập nội dung).")

        # 2-4. Attach gallery photo #N ONLY if not already attached (prevents duplicates on retry)
        if not image_already_attached:
            _check_watchdog("attach_photo_open")
            gal_pt: tuple[int, int] | None = None
            if not gallery_already_open:
                gal_pt = _find_clickable_in_rect(
                    composer_xml,
                    0,
                    int(h * 0.84),
                    int(w * 0.20),
                    h,
                    prefer="left",
                ) or _find_clickable_in_rect(
                    composer_xml,
                    0,
                    int(h * 0.72),
                    int(w * 0.25),
                    h,
                    prefer="bottom",
                )
                if not gal_pt:
                    raise MuMuError("Không tìm thấy nút chọn ảnh/thư viện trong khung 'Bài viết mới'.")
                self.mumu.adb_tap(serial, gal_pt[0], gal_pt[1])
                time.sleep(act_delay)

            target_idx = max(0, int(cfg.post_image_number) - 1)
            deadline = min(step_deadline, time.monotonic() + 8.0)
            max_g_polls = max(6, int(8.0 / poll_s) + 6)
            g_polls = 0
            t_start = time.monotonic()
            retried_gal = False
            tiles: list[tuple[int, int]] = []
            while time.monotonic() < deadline and g_polls < max_g_polls and not tiles:
                g_polls += 1
                if stop_check and stop_check():
                    return "Đã dừng đăng bài"
                try:
                    gal_xml = self.mumu.dump_ui_xml(serial, timeout=6, retries=1)
                    tiles = _find_gallery_tiles(gal_xml, w, h, gal_cfg)
                    if not tiles and not retried_gal and gal_pt and (time.monotonic() - t_start) >= 2.0 and "Bài viết mới" in gal_xml:
                        retried_gal = True
                        self.mumu.adb_tap(serial, gal_pt[0], gal_pt[1])
                        time.sleep(act_delay)
                        continue
                except Exception:
                    pass
                if not tiles:
                    time.sleep(poll_s)
            if not tiles:
                raise MuMuError("Không tải được lưới ảnh trong thư viện khi đăng bài.")
            safe_idx = min(target_idx, len(tiles) - 1)
            pick_pt = tiles[safe_idx]
            self.mumu.adb_tap(serial, pick_pt[0], pick_pt[1])
            time.sleep(act_delay)

            _check_watchdog("gallery_add")
            add_res = self.ui.smart_click(
                inst,
                "gallery.add",
                timeout=min(6.0, max(1.0, step_deadline - time.monotonic())),
                allow_hide_keyboard=False,
                expect_gone=True,
                verify_timeout=1.5,
                stop_check=stop_check,
            )
            if not add_res.ok:
                raise MuMuError("Không thấy nút 'Thêm' sáng lên sau khi chọn ảnh đăng bài.")
            time.sleep(max(0.35, act_delay))

        # 5. Execute 3-tier resilient paste (`safe_paste_post_content`) + strict XML verification
        paste_tier_note = ""
        if not text_already_filled:
            _check_watchdog("safe_paste")
            paste_res = self.safe_paste_post_content(
                inst,
                post_text,
                max_refocus_retries=1,
                step_deadline=step_deadline,
                stop_check=stop_check,
                on_log=on_log,
            )
            if stop_check and stop_check():
                return "Đã dừng trước khi bấm Đăng"
            if not paste_res.ok:
                art_dir = (paste_res.debug_artifacts or {}).get("dir", "logs/debug_paste")
                raise MuMuError(f"{paste_res.message} (Debug: {art_dir})")
            paste_tier_note = f" [PASTE Tầng {paste_res.tier_used}/3]"
            time.sleep(max(0.45, act_delay))

        if stop_check and stop_check():
            return "Đã dừng trước khi bấm Đăng"

        # 6. Verified Publish Loop (bounded by both max_polls and step_deadline Watchdog)
        def _wait_composer_closed(wait_sec: float) -> tuple[bool, dict[str, Any]]:
            deadline = min(step_deadline, time.monotonic() + wait_sec)
            max_w_polls = max(6, int((wait_sec + 10.5) / poll_s) + 8)
            w_polls = 0
            extended_for_upload = False
            last_st: dict[str, Any] = {"is_open": True, "has_task_popup": False}
            while w_polls < max_w_polls and (w_polls == 0 or time.monotonic() < deadline):
                w_polls += 1
                if stop_check and stop_check():
                    return False, last_st
                try:
                    c_xml = self.mumu.dump_ui_xml(serial, timeout=5, retries=1, compressed=False)
                except Exception:
                    c_xml = ""
                if c_xml:
                    last_st = _inspect_composer_xml(c_xml, post_text, h)
                    if last_st["has_task_popup"] or not last_st["is_open"]:
                        return True, last_st
                    if last_st["publish_disabled"] and not extended_for_upload:
                        extended_for_upload = True
                        deadline = min(step_deadline, max(deadline, time.monotonic() + 10.0))
                if time.monotonic() >= deadline:
                    return False, last_st
                time.sleep(poll_s)
            return False, last_st

        published = False
        for pub_attempt in range(1, 5):
            if stop_check and stop_check():
                return "Đã dừng trước khi bấm Đăng"
            _check_watchdog(f"publish_attempt_{pub_attempt}")

            live_xml = ""
            try:
                live_xml = self.mumu.dump_ui_xml(serial, timeout=5, retries=1, compressed=False)
            except Exception:
                pass
            live_st = _inspect_composer_xml(live_xml, post_text, h) if live_xml else {}
            if live_xml and (live_st.get("has_task_popup") or not live_st.get("is_open")):
                published = True
                break
            if live_st.get("publish_disabled"):
                closed, _ = _wait_composer_closed(10.0)
                if closed:
                    published = True
                    break

            safe_pt = live_st.get("publish_safe_pt")
            neutral_pt = live_st.get("header_neutral_pt")

            if pub_attempt == 1:
                if safe_pt:
                    self.mumu.adb_tap(serial, safe_pt[0], safe_pt[1])
                else:
                    pub_res = self.ui.wait_and_click(
                        inst,
                        "post.publish",
                        timeout=min(4.0, max(1.0, step_deadline - time.monotonic())),
                        allow_ratio_fallback=False,
                        stop_check=stop_check,
                    )
                    if not pub_res.ok:
                        raise MuMuError("Không tìm thấy nút 'Đăng' sáng (enabled=true) trong khung 'Bài viết mới'.")
            elif pub_attempt == 2:
                if neutral_pt:
                    self.mumu.adb_tap(serial, neutral_pt[0], neutral_pt[1])
                    time.sleep(max(0.3, act_delay))
                if safe_pt:
                    self.mumu.adb_tap(serial, safe_pt[0], safe_pt[1])
                else:
                    self.ui.wait_and_click(inst, "post.publish", timeout=3.0, allow_ratio_fallback=False, stop_check=stop_check)
            elif pub_attempt == 3:
                clicked_native = False
                hit = self.ui.find_element(serial, "post.publish", timeout=2.5, stop_check=stop_check)
                if hit is not None:
                    el, pt, _lbl, _is_xp = hit
                    try:
                        with self.mumu._get_serial_lock(serial):
                            el.click()
                        clicked_native = True
                    except Exception:
                        pass
                    if not clicked_native:
                        self.mumu.adb_tap(serial, pt[0], pt[1])
                elif safe_pt:
                    self.mumu.adb_tap(serial, safe_pt[0], safe_pt[1])
            else:
                if neutral_pt:
                    self.mumu.adb_tap(serial, neutral_pt[0], neutral_pt[1])
                    time.sleep(max(0.3, act_delay))
                hit = self.ui.find_element(serial, "post.publish", timeout=2.5, stop_check=stop_check)
                if hit is not None:
                    el, pt, _lbl, _is_xp = hit
                    try:
                        with self.mumu._get_serial_lock(serial):
                            el.click()
                    except Exception:
                        self.mumu.adb_tap(serial, safe_pt[0] if safe_pt else pt[0], safe_pt[1] if safe_pt else pt[1])
                elif safe_pt:
                    self.mumu.adb_tap(serial, safe_pt[0], safe_pt[1])

            closed, _ = _wait_composer_closed(2.4)
            if closed:
                published = True
                break

        if not published:
            self._save_debug_artifacts(
                serial,
                inst.name,
                "publish_not_closed",
                debug_dir=self._resolve_repo_dir("debug_paste_dir", "logs/debug_paste"),
                error_message="Bấm 'Đăng' chưa đóng được khung 'Bài viết mới'.",
            )
            raise MuMuError("Đã dán nội dung nhưng bấm 'Đăng' chưa đóng được khung 'Bài viết mới' (bài chưa được đăng).")

        # 7. Dismiss 'Chúc mừng! Đăng bài lần đầu tiên' popup cleanly
        dismissed = self.dismiss_overlay_popups(
            serial,
            max_wait=float(self.perf.get("overlay_wait_after_task", 2.0)),
            stop_check=stop_check,
        )
        note = f"Đã đăng bài + ảnh #{cfg.post_image_number}{paste_tier_note}"
        if dismissed:
            note += f" | Bỏ qua popup ({', '.join(dismissed)})"
        return note

    def _goto_search_screen(
        self,
        inst: MuMuInstance,
        stop_check: Callable[[], bool] | None = None,
    ) -> bool:
        serial = inst.serial
        wait_t = min(4.0, float(self.perf.get("step_timeout", 12.0)))
        for _ in range(5):
            if stop_check and stop_check():
                return False
            act = _activity_name(self.mumu.get_current_focus(serial))
            if act == "SearchScreen":
                return True
            if act in ("ProfileSettingScreen", "EditProfileScreen", "UserProfileScreen", "PostDetailScreen"):
                self._tap_back_button(serial)
                self.ui.wait_screen_ready(serial, ("NewsfeedScreen", "ProfileScreen"), timeout=wait_t, stop_check=stop_check)
                continue
            if act == "ProfileScreen":
                self._tap_bottom_tab(serial, "home")
                self.ui.wait_screen_ready(serial, ("NewsfeedScreen",), timeout=wait_t, stop_check=stop_check)
                continue
            if act == "NewsfeedScreen":
                s_res = self.ui.smart_click(
                    inst,
                    "newsfeed.search_button",
                    timeout=1.8,
                    allow_hide_keyboard=False,
                    expect_appear="search.input",
                    verify_timeout=1.5,
                    capture_on_error=False,
                    stop_check=stop_check,
                )
                if not s_res.ok:
                    self.ui.perform_named_swipe(serial, "newsfeed_scroll_top", duration_ms=200)
                    s_res = self.ui.smart_click(
                        inst,
                        "newsfeed.search_button",
                        timeout=3.0,
                        allow_hide_keyboard=False,
                        expect_appear="search.input",
                        verify_timeout=1.5,
                        stop_check=stop_check,
                    )
                if not s_res.ok:
                    raise MuMuError("Không tìm thấy nút Tìm kiếm trên thanh tiêu đề trang chủ.")
                self.ui.wait_screen_ready(serial, ("SearchScreen",), timeout=wait_t, stop_check=stop_check)
                continue
            if not self._dismiss_popups(serial):
                time.sleep(float(self.perf.get("poll_interval", 0.25)))
        return _activity_name(self.mumu.get_current_focus(serial)) == "SearchScreen"

    def reload_profile_once(
        self,
        inst: MuMuInstance,
        *,
        timeout: float | None = None,
        stop_check: Callable[[], bool] | None = None,
    ) -> int | None:
        """
        Single-shot ProfileScreen pull-to-refresh (`<= 10s` hard timeout, NEVER loops pulling).
        Returns observed integer balance if readable, else None.
        """
        serial = inst.serial
        max_s = min(10.0, max(2.0, float(timeout or self.settings.get("profile_reload_timeout", 10.0))))
        deadline = time.monotonic() + max_s
        if not self._goto_profile_screen(inst, stop_check=stop_check):
            return None
        if stop_check and stop_check():
            return None
        self._check_and_tap_overlay(serial)
        if time.monotonic() < deadline:
            self.ui.perform_named_swipe(serial, "profile_refresh", duration_ms=320)
            wait_rem = min(float(self.perf.get("balance_refresh_wait", 1.0)), max(0.0, deadline - time.monotonic()))
            if wait_rem > 0:
                time.sleep(wait_rem)
        if time.monotonic() >= deadline:
            return None
        self._check_and_tap_overlay(serial)
        try:
            xml = self.mumu.dump_ui_xml(serial, timeout=min(5, max(2, int(deadline - time.monotonic()) + 1)), retries=1)
            return _read_profile_corn_balance(xml)
        except Exception:
            return None

    def wait_for_corn_balance(
        self,
        inst: MuMuInstance,
        required_amount: int,
        max_retries: int = 1,
        retry_wait: float = 1.0,
        stop_check: Callable[[], bool] | None = None,
    ) -> int | None:
        """Bounded single-pull Profile balance check (hard-capped at <=1 pull, <=10s to forbid endless refresh loops)."""
        _ = (required_amount, max_retries, retry_wait)
        return self.reload_profile_once(inst, timeout=10.0, stop_check=stop_check)

    def _force_restart_app_for_reload(
        self,
        inst: MuMuInstance,
        *,
        timeout: float | None = None,
        stop_check: Callable[[], bool] | None = None,
    ) -> str:
        """Reload 2/2: clean `am force-stop` + relaunch VBAP and wait for main screen (`<= 12s` hard cap)."""
        serial = inst.serial
        max_s = min(12.0, max(3.0, float(timeout or self.settings.get("app_relaunch_timeout", 12.0))))
        deadline = time.monotonic() + max_s
        if hasattr(self.mumu, "force_stop_and_relaunch"):
            self.mumu.force_stop_and_relaunch(inst, cooldown_seconds=1.0)
        else:
            self.mumu._adb(["shell", "am", "force-stop", "com.halotimesgroup.vbap.app"], serial=serial, timeout=8)
            time.sleep(1.0)
            self.mumu._adb(
                ["shell", "am", "start", "-n", "com.halotimesgroup.vbap.app/com.halotimesgroup.vbap.SplashActivity"],
                serial=serial,
                timeout=10,
            )
        rem = max(1.0, deadline - time.monotonic())
        act = self.ui.wait_screen_ready(
            serial,
            ("NewsfeedScreen", "ProfileScreen", "PostDetailScreen"),
            timeout=rem,
            stop_check=stop_check,
        )
        if time.monotonic() < deadline:
            self.dismiss_overlay_popups(serial, max_wait=min(1.2, max(0.2, deadline - time.monotonic())), stop_check=stop_check)
        return act

    def _resolve_target_post_url(self, cfg: SmartMacroConfig) -> str:
        """Resolve Deep Link `target_post_url` from SmartMacroConfig or `config/settings.json`."""
        explicit = (cfg.target_post_url or "").strip()
        if explicit:
            return explicit
        raw_user = (cfg.target_user or "").strip()
        if raw_user.startswith(("http://", "https://", "vbap://")):
            return raw_user
        cfg_url = str(self.settings.get("target_post_url") or "").strip()
        cfg_user = str(self.settings.get("target_user") or "giahoaino1").strip().lower()
        if cfg_url and (not raw_user or raw_user.lower() == cfg_user):
            return cfg_url
        return ""

    def _tap_corn_tier(
        self,
        serial: str,
        corn_pt: tuple[int, int],
        tier: int,
        stop_check: Callable[[], bool] | None = None,
    ) -> bool:
        """Long-press 'Tặng bắp' once and tap exact 'Tặng {tier} bắp' selector once (zero spam)."""
        cx, cy = corn_pt
        hold_ms = int(self.perf.get("long_press_duration_ms", 700))
        poll_s = max(0.05, float(self.perf.get("poll_interval", 0.25)))
        act_delay = float(self.perf.get("action_delay", 0.25))
        self.mumu.adb_swipe(serial, cx, cy, cx, cy, hold_ms)

        target_label = f"Tặng {tier} bắp"
        hit = self.ui.find_element(
            serial,
            [
                {"description": target_label, "clickable": True, "enabled": True},
                {"text": target_label},
                {"text": str(tier)},
            ],
            timeout=3.5,
            poll_interval=poll_s,
            stop_check=stop_check,
        )
        if hit is None:
            return False
        self.mumu.adb_tap(serial, hit[1][0], hit[1][1])
        time.sleep(act_delay)
        return True

    def _open_target_post_for_drop(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        stop_check: Callable[[], bool] | None = None,
    ) -> tuple[tuple[int, int], int | None]:
        """
        Open target post directly via Deep Link (`target_post_url` -> `PostDetailScreen`),
        falling back to user search ONLY when no Deep Link URL is configured for a custom user.
        Preserves optional author follow ('Theo dõi') and returns `(corn_button_pt, before_corn_count)`.
        """
        serial = inst.serial
        poll_s = max(0.05, float(self.perf.get("poll_interval", 0.25)))
        act_delay = float(self.perf.get("action_delay", 0.25))
        w_s, h_s = self.mumu.get_screen_size(serial)
        corn_cfg_local = self.ui.selectors.region("corn_bar")
        post_url = self._resolve_target_post_url(cfg)

        if post_url:
            self.mumu._adb(
                [
                    "shell",
                    "am",
                    "start",
                    "-a",
                    "android.intent.action.VIEW",
                    "-p",
                    "com.halotimesgroup.vbap.app",
                    "-d",
                    post_url,
                ],
                serial=serial,
                timeout=10,
            )
            self.ui.wait_screen_ready(
                serial,
                ("PostDetailScreen", "UserProfileScreen"),
                timeout=min(6.0, float(self.perf.get("step_timeout", 12.0))),
                stop_check=stop_check,
            )
            self._check_and_tap_overlay(serial)

            # Non-breaking Follow Author check if visible on PostDetailScreen / UserProfileScreen
            if cfg.follow_post_author and bool(self.settings.get("follow_post_author", True)):
                try:
                    f_hit = self.ui.find_element(serial, "post.follow_author", timeout=0.0, stop_check=stop_check)
                    if f_hit is not None:
                        self.mumu.adb_tap(serial, f_hit[1][0], f_hit[1][1])
                        time.sleep(act_delay)
                except Exception:
                    pass

            hit_c = self.ui.find_element(serial, "corn.gift_button", timeout=2.5, poll_interval=poll_s, stop_check=stop_check)
            if hit_c is None:
                for _ in range(2):
                    if stop_check and stop_check():
                        break
                    self.ui.perform_named_swipe(serial, "user_post_scroll", duration_ms=220)
                    hit_c = self.ui.find_element(serial, "corn.gift_button", timeout=0.8, poll_interval=poll_s, stop_check=stop_check)
                    if hit_c is not None:
                        break
            if hit_c is not None:
                p_xml = self.mumu.dump_ui_xml(serial, timeout=5, retries=1, compressed=True)
                cnt = _read_post_corn_count(p_xml, hit_c[1][1], w_s, h_s, corn_cfg_local)
                return hit_c[1], cnt

        # Fallback: search by username when Deep Link URL is unavailable
        target = (cfg.target_user or "").strip()
        if not target:
            raise MuMuError("Chưa cấu hình target_post_url hoặc target_user để mở bài viết thả bắp.")
        if not self._goto_search_screen(inst, stop_check=stop_check):
            raise MuMuError("Không mở được màn hình Tìm kiếm (SearchScreen).")
        in_res = self.ui.safe_input_text(inst, "search.input", target, input_mode="unicode", clear_first=False, timeout=4.0)
        if not in_res.ok:
            raise MuMuError("Không tìm thấy ô nhập 'Tìm kiếm' trên màn hình SearchScreen.")
        time.sleep(act_delay)
        self.mumu._adb(["shell", "input", "keyevent", "66"], serial=serial, timeout=6)

        user_hit = self.ui.find_element(
            serial,
            [
                {"descriptionContains": target, "clickable": True, "enabled": True},
                {"textContains": target},
            ],
            timeout=5.0,
            poll_interval=poll_s,
            min_y_ratio=0.18125,
            stop_check=stop_check,
        )
        if user_hit is None:
            raise MuMuError(f"Không tìm thấy người dùng '{target}' trong kết quả tìm kiếm.")
        self.mumu.adb_tap(serial, user_hit[1][0], user_hit[1][1])

        prof_act = self.ui.wait_screen_ready(
            serial,
            ("UserProfileScreen", "PostDetailScreen"),
            timeout=float(self.perf.get("step_timeout", 12.0)),
            stop_check=stop_check,
        )
        if prof_act not in ("UserProfileScreen", "PostDetailScreen"):
            raise MuMuError(f"Không mở được trang cá nhân của '{target}' (đang ở: {prof_act}).")

        if cfg.follow_post_author and bool(self.settings.get("follow_post_author", True)):
            try:
                f_hit = self.ui.find_element(serial, "post.follow_author", timeout=0.0, stop_check=stop_check)
                if f_hit is not None:
                    self.mumu.adb_tap(serial, f_hit[1][0], f_hit[1][1])
                    time.sleep(act_delay)
            except Exception:
                pass

        for _ in range(5):
            if stop_check and stop_check():
                raise MuMuError("Đã dừng trước khi thả bắp")
            self.ui.perform_named_swipe(serial, "user_post_scroll", duration_ms=240)
            hit_c = self.ui.find_element(serial, "corn.gift_button", timeout=0.7, poll_interval=poll_s, stop_check=stop_check)
            if hit_c is not None:
                p_xml = self.mumu.dump_ui_xml(serial, timeout=5, retries=1, compressed=True)
                cnt = _read_post_corn_count(p_xml, hit_c[1][1], w_s, h_s, corn_cfg_local)
                return hit_c[1], cnt
        raise MuMuError(f"Không tìm thấy nút 'Tặng bắp' trên bài viết của '{target}'.")

    def _attempt_single_drop_20(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        phase_tag: str,
        single_amount: int,
        stop_check: Callable[[], bool] | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> tuple[bool, int | None, int | None, str]:
        """
        Execute `SINGLE_DROP_20`:
        - Open target post via Deep Link (`target_post_url`).
        - Drop EXACTLY 1 single bundle of `single_amount` (20) corn (zero splitting, zero blind repeat taps).
        - Verify counter increased by `>= single_amount` or explicit success confirmation appeared.
        Returns `(ok, before_count, after_count, detail_reason)`.
        """
        serial = inst.serial
        poll_s = max(0.05, float(self.perf.get("poll_interval", 0.25)))
        refresh_wait = float(self.perf.get("balance_refresh_wait", 1.0))
        insufficient_words = ("không đủ", "chưa đủ", "số dư không", "not enough", "insufficient", "thất bại")
        success_words = ("tặng bắp thành công", "đã tặng 20 bắp", f"đã tặng {single_amount} bắp")

        def _emit(msg: str) -> None:
            logger.info("[%s] %s", inst.name, msg)
            if on_log is not None:
                try:
                    on_log(msg)
                except Exception:
                    pass

        _emit(f"{phase_tag} Mở Deep Link bài viết & thực hiện thả đúng 1 lần {single_amount} bắp...")
        try:
            corn_pt, before_cnt = self._open_target_post_for_drop(inst, cfg, stop_check=stop_check)
        except Exception as open_exc:
            _emit(f"{phase_tag} Chưa mở được bài viết / nút Tặng bắp: {open_exc}")
            return False, None, None, f"open_failed: {open_exc}"

        if stop_check and stop_check():
            return False, before_cnt, before_cnt, "stopped"

        if not self._tap_corn_tier(serial, corn_pt, single_amount, stop_check=stop_check):
            self._dismiss_popups(serial)
            _emit(f"{phase_tag} Không thấy/không bấm được nút 'Tặng {single_amount} bắp'.")
            return False, before_cnt, before_cnt, "tier_button_missing"

        w, h = self.mumu.get_screen_size(serial)
        corn_cfg = self.ui.selectors.region("corn_bar")
        verify_window = max(2.4, min(3.5, 2.2 + refresh_wait * 0.5))
        deadline = time.monotonic() + verify_window
        max_polls = max(6, int(verify_window / poll_s) + 8)
        polls = 0
        after_cnt = before_cnt

        while polls < max_polls and (polls == 0 or time.monotonic() < deadline):
            polls += 1
            if stop_check and stop_check():
                return False, before_cnt, after_cnt, "stopped"
            try:
                last_xml = self.mumu.dump_ui_xml(serial, timeout=4, retries=1, compressed=True)
            except Exception:
                last_xml = ""
            if last_xml:
                low_after = last_xml.lower()
                if any(w_err in low_after for w_err in insufficient_words):
                    self._dismiss_popups(serial)
                    _emit(f"{phase_tag} App báo chưa đủ {single_amount} bắp.")
                    return False, before_cnt, after_cnt, "insufficient_balance"
                after_cnt = _read_post_corn_count(last_xml, corn_pt[1], w, h, corn_cfg)
                if before_cnt is not None and after_cnt is not None and (after_cnt - before_cnt) >= single_amount:
                    _emit(f"{phase_tag} XÁC NHẬN THÀNH CÔNG ({before_cnt} → {after_cnt}, +{after_cnt - before_cnt} bắp).")
                    return True, before_cnt, after_cnt, "counter_verified"
                if any(sw in low_after for sw in success_words):
                    _emit(f"{phase_tag} XÁC NHẬN THÀNH CÔNG qua thông báo thả {single_amount} bắp.")
                    return True, before_cnt, after_cnt, "toast_verified"
                if before_cnt is None and f"Tặng {single_amount} bắp" not in last_xml and after_cnt is not None:
                    return True, before_cnt, after_cnt, "counter_present_after_close"
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            time.sleep(min(poll_s, rem))

        # Single anti-lag settle check (prevents false failure when backend credits at ~2.3s)
        if refresh_wait > 0:
            time.sleep(min(0.6, refresh_wait))
        try:
            recheck_xml = self.mumu.dump_ui_xml(serial, timeout=4, retries=1, compressed=True)
            low_rc = recheck_xml.lower()
            if any(w_err in low_rc for w_err in insufficient_words):
                self._dismiss_popups(serial)
                return False, before_cnt, after_cnt, "insufficient_balance"
            recheck_cnt = _read_post_corn_count(recheck_xml, corn_pt[1], w, h, corn_cfg)
            if recheck_cnt is not None:
                after_cnt = recheck_cnt
            if before_cnt is not None and after_cnt is not None and (after_cnt - before_cnt) >= single_amount:
                _emit(f"{phase_tag} XÁC NHẬN THÀNH CÔNG sau nhịp trễ ({before_cnt} → {after_cnt}).")
                return True, before_cnt, after_cnt, "counter_verified_late"
        except Exception:
            pass

        _emit(f"{phase_tag} Thả {single_amount} bắp chưa thành công (bộ đếm: {before_cnt} → {after_cnt}).")
        return False, before_cnt, after_cnt, "counter_unchanged"

    def drop_corn_on_user(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        stop_check: Callable[[], bool] | None = None,
        *,
        skip_pre_balance_check: bool | None = None,
        allow_mission_redo: bool = True,
        on_log: Callable[[str], None] | None = None,
    ) -> str:
        """
        Strict 4-Phase Corn State Machine (`SINGLE_DROP_20` -> `<=2 RELOADS` -> `REDO_MISSIONS` -> `HARD_LOGOUT_GUARD`):
          1) `[DROP_20 Lần đầu]`: Open post via Deep Link (`target_post_url`), drop 1 single bundle of 20 corn.
          2) `[RELOAD_DROP 1/2]` & `[RELOAD_DROP 2/2]` (`MAX_DROP_RELOAD_ATTEMPTS=2`):
             - Reload 1/2: Pull-to-refresh ProfileScreen 1 single swipe (`<=10s`) -> Deep Link -> try 1x20 corn.
             - Reload 2/2: `am force-stop` + relaunch VBAP (`<=12s`) -> Deep Link -> try 1x20 corn.
             - Hard cutoff after 2 reloads (NEVER reloads a 3rd time!).
          3) `[REDO_MISSIONS: AVATAR -> INFO -> POST]` (`MAX_MISSION_REDO_CYCLES=1`):
             - Re-run Avatar -> Company/Location -> Create Post (`safe_paste_post_content` + `#vbap`).
             - Wait `3-5s` + 1 single Profile refresh -> Deep Link -> try 1x20 corn (+ max 1 post-redo reload).
          4) `HARD_LOGOUT_GUARD`:
             - If 20 corn confirmed -> unlock `can_logout_guard = True` (`[ALLOW_LOGOUT]`).
             - Else -> lock logout (`[BLOCK_LOGOUT]`), save PNG+XML to `logs/debug_incomplete/`,
               record `status='INCOMPLETE_CORN', logged_out=False` in `data/accounts_tracker.json`,
               and raise `IncompleteCornLogoutBlockedError` to halt cleanly without logging out.
        """
        _ = skip_pre_balance_check
        serial = inst.serial
        target_label = (cfg.target_user or "").strip() or self._resolve_target_post_url(cfg)
        if not target_label:
            return "Bỏ qua thả bắp (chưa cấu hình target_post_url / target_user)"

        single_amount = int(cfg.corn_amount or self.settings.get("single_drop_amount", 20))
        max_reloads = max(0, int(self.settings.get("max_drop_reload_attempts", 2)))
        max_redo_cycles = max(0, int(self.settings.get("max_mission_redo_cycles", 1))) if allow_mission_redo else 0
        post_redo_reloads = max(0, int(self.settings.get("post_redo_max_reloads", 1)))
        redo_settle_s = max(0.0, float(self.settings.get("redo_settle_wait_seconds", 3.5)))
        post_url = self._resolve_target_post_url(cfg)

        # Lock logout guard by default until exact 20-corn single drop is verified!
        self._can_logout_guard[serial] = False
        self._last_corn_dropped[serial] = 0
        self._last_reload_attempts[serial] = 0
        self._last_redo_cycles[serial] = 0

        def _emit(msg: str) -> None:
            logger.info("[%s] %s", inst.name, msg)
            if on_log is not None:
                try:
                    on_log(msg)
                except Exception:
                    pass

        def _unlock_and_finish(before_c: int | None, after_c: int | None, reloads_used: int, redos_used: int) -> str:
            self._can_logout_guard[serial] = True
            self._incomplete_corn_locked_serials.discard(serial)
            self._last_corn_dropped[serial] = single_amount
            self._last_reload_attempts[serial] = reloads_used
            self._last_redo_cycles[serial] = redos_used
            cnt_note = f" ({before_c} → {after_c})" if (before_c is not None and after_c is not None) else ""
            msg = f"Đã thả đủ {single_amount}/{single_amount} bắp cho '{target_label}'{cnt_note}"
            _emit(f"[ALLOW_LOGOUT] {msg} -> Đã mở khóa can_logout_guard.")
            return msg

        # --- PHASE 1: SINGLE_DROP_20 (Initial attempt) ---
        ok0, b0, a0, last_reason = self._attempt_single_drop_20(
            inst,
            cfg,
            "[DROP_20 Lần đầu]",
            single_amount,
            stop_check=stop_check,
            on_log=on_log,
        )
        if ok0:
            return _unlock_and_finish(b0, a0, reloads_used=0, redos_used=0)
        if stop_check and stop_check():
            return "Đã dừng trước khi hoàn tất thả bắp"

        # --- PHASE 2: BOUNDED RELOAD RETRIES (HARD CAP = 2) ---
        reloads_used = 0
        for reload_idx in range(1, max_reloads + 1):
            if stop_check and stop_check():
                return "Đã dừng giữa pha load lại thả bắp"
            reloads_used = reload_idx
            tag = f"[RELOAD_DROP {reload_idx}/{max_reloads}]"
            if reload_idx == 1:
                _emit(f"{tag} Quay về Hồ sơ kéo tải lại đúng 1 nhịp (timeout <= 10s)...")
                self.reload_profile_once(inst, timeout=10.0, stop_check=stop_check)
            else:
                _emit(f"{tag} Đóng mở lại app sạch lag (am force-stop + relaunch <= 12s)...")
                self._force_restart_app_for_reload(inst, timeout=12.0, stop_check=stop_check)

            if stop_check and stop_check():
                return "Đã dừng giữa pha load lại thả bắp"
            ok_r, br, ar, last_reason = self._attempt_single_drop_20(
                inst,
                cfg,
                tag,
                single_amount,
                stop_check=stop_check,
                on_log=on_log,
            )
            if ok_r:
                return _unlock_and_finish(br, ar, reloads_used=reloads_used, redos_used=0)

        _emit(
            f"[HARD_CUTOFF_RELOAD] Đã hết đúng {reloads_used}/{max_reloads} lần load lại mà vẫn chưa thả được "
            f"{single_amount} bắp -> DỪNG LOAD NGAY LẬP TỨC!"
        )

        # --- PHASE 3: REDO_MISSIONS (AVATAR -> INFO -> POST), HARD CAP = 1 ---
        redos_used = 0
        for cycle_idx in range(1, max_redo_cycles + 1):
            if stop_check and stop_check():
                return "Đã dừng trước khi làm lại nhiệm vụ"
            redos_used = cycle_idx
            _emit(
                f"[REDO_MISSIONS: AVATAR -> INFO -> POST] (Chu kỳ {cycle_idx}/{max_redo_cycles}) "
                "Bắt đầu làm lại trọn bộ 3 nhiệm vụ kiếm bắp..."
            )

            # 3.1 Redo Avatar
            if cfg.change_avatar:
                _emit("[REDO_MISSIONS: AVATAR -> INFO -> POST] 1/3: Thay lại Avatar...")
                self.change_avatar(inst, cfg, stop_check=stop_check)
                self.dismiss_overlay_popups(serial, max_wait=1.5, stop_check=stop_check)

            if stop_check and stop_check():
                return "Đã dừng khi đang làm lại nhiệm vụ"

            # 3.2 Redo Company & Location
            if cfg.company.strip() or cfg.location.strip():
                _emit("[REDO_MISSIONS: AVATAR -> INFO -> POST] 2/3: Đổi lại Thông tin Doanh nghiệp & Địa danh...")
                self.update_company_and_location(inst, cfg, stop_check=stop_check, force_reselect=True)

            if stop_check and stop_check():
                return "Đã dừng khi đang làm lại nhiệm vụ"

            # 3.3 Redo Create Post (via safe_paste_post_content + #vbap)
            if cfg.create_post:
                _emit("[REDO_MISSIONS: AVATAR -> INFO -> POST] 3/3: Đăng lại bài viết (#vbap)...")
                effective_post_text = ensure_vbap_hashtag(cfg.post_text or load_default_post_text())
                post_cfg = cfg if cfg.post_text.strip() else replace(cfg, post_text=effective_post_text)
                self.create_post(inst, post_cfg, stop_check=stop_check, on_log=on_log)

            if stop_check and stop_check():
                return "Đã dừng sau khi làm lại nhiệm vụ"

            # Settle 3-5s + pull-to-refresh ProfileScreen ONCE -> re-open Deep Link -> single drop 20
            if redo_settle_s > 0:
                settle_deadline = time.monotonic() + redo_settle_s
                poll_s = max(0.05, float(self.perf.get("poll_interval", 0.25)))
                max_s_polls = max(4, int(redo_settle_s / poll_s) + 6)
                s_polls = 0
                while time.monotonic() < settle_deadline and s_polls < max_s_polls:
                    s_polls += 1
                    if stop_check and stop_check():
                        return "Đã dừng khi chờ đồng bộ bắp sau REDO_MISSIONS"
                    rem_s = settle_deadline - time.monotonic()
                    if rem_s <= 0:
                        break
                    time.sleep(min(poll_s, rem_s))

            _emit("[REDO_MISSIONS: AVATAR -> INFO -> POST] Kéo tải lại Profile đúng 1 lần duy nhất trước khi thả lại...")
            self.reload_profile_once(inst, timeout=10.0, stop_check=stop_check)

            ok_m, bm, am, last_reason = self._attempt_single_drop_20(
                inst,
                cfg,
                f"[DROP_20 Sau REDO_MISSIONS {cycle_idx}/{max_redo_cycles}]",
                single_amount,
                stop_check=stop_check,
                on_log=on_log,
            )
            if ok_m:
                return _unlock_and_finish(bm, am, reloads_used=reloads_used, redos_used=redos_used)

            # Allow at most 1 lightweight reload if backend reward lagged slightly after redo
            for post_r_idx in range(1, post_redo_reloads + 1):
                if stop_check and stop_check():
                    return "Đã dừng khi thử lại sau REDO_MISSIONS"
                self.reload_profile_once(inst, timeout=10.0, stop_check=stop_check)
                ok_mr, bmr, amr, last_reason = self._attempt_single_drop_20(
                    inst,
                    cfg,
                    f"[RELOAD_DROP Sau REDO {post_r_idx}/{post_redo_reloads}]",
                    single_amount,
                    stop_check=stop_check,
                    on_log=on_log,
                )
                if ok_mr:
                    return _unlock_and_finish(bmr, amr, reloads_used=reloads_used + post_r_idx, redos_used=redos_used)

        # --- PHASE 4: HARD_LOGOUT_GUARD (BLOCK LOGOUT, SAVE DEBUG, RECORD INCOMPLETE_CORN) ---
        self._can_logout_guard[serial] = False
        self._incomplete_corn_locked_serials.add(serial)
        self._last_corn_dropped[serial] = 0
        self._last_reload_attempts[serial] = reloads_used
        self._last_redo_cycles[serial] = redos_used

        block_msg = (
            "[BLOCK_LOGOUT] Đã load 2 lần + làm lại nhiệm vụ nhưng vẫn chưa thả đủ 20 bắp — GIỮ NGUYÊN ĐĂNG NHẬP"
        )
        _emit(block_msg)

        inc_arts = self._save_debug_artifacts(
            serial,
            inst.name,
            "incomplete_corn",
            debug_dir=self._resolve_repo_dir("debug_incomplete_dir", "logs/debug_incomplete"),
            error_message=f"{block_msg} (reason={last_reason})",
        )
        rec = self.tracker.record_account(
            device_id=inst.name,
            serial=serial,
            status="INCOMPLETE_CORN",
            logged_out=False,
            corn_dropped=0,
            target_amount=single_amount,
            phone=cfg.account_phone,
            order_id=cfg.account_order_id,
            display_name=cfg.display_name,
            target_post_url=post_url,
            target_user=cfg.target_user,
            reload_attempts=reloads_used,
            redo_cycles=redos_used,
            note=f"{block_msg} | reason={last_reason}",
            artifacts=inc_arts,
        )
        raise IncompleteCornLogoutBlockedError(
            block_msg,
            corn_dropped=0,
            target_amount=single_amount,
            artifacts=inc_arts,
            tracker_record=rec,
        )

    def logout_and_open_register(
        self,
        inst: MuMuInstance,
        stop_check: Callable[[], bool] | None = None,
        *,
        require_corn_guard: bool = False,
    ) -> str:
        """
        End-of-cycle reset protected by `HARD_LOGOUT_GUARD`:
        NEVER logs out if `serial` is locked by `INCOMPLETE_CORN` or when `require_corn_guard=True`
        and `can_logout_guard` has not been unlocked by a verified 20-corn drop!
        """
        serial = inst.serial
        if serial in self._incomplete_corn_locked_serials or (
            require_corn_guard and not self._can_logout_guard.get(serial, False)
        ):
            guard_msg = (
                "[BLOCK_LOGOUT] CHẶN ĐỨNG LỆNH ĐĂNG XUẤT: Chưa xác nhận thả đủ 20 bắp — GIỮ NGUYÊN ĐĂNG NHẬP"
            )
            logger.error("[%s] %s", inst.name, guard_msg)
            raise IncompleteCornLogoutBlockedError(guard_msg, corn_dropped=self._last_corn_dropped.get(serial, 0))

        wait_t = min(4.0, float(self.perf.get("step_timeout", 12.0)))
        poll_s = float(self.perf.get("poll_interval", 0.25))
        act_delay = float(self.perf.get("action_delay", 0.25))

        # 1. Navigate cleanly to ProfileSettingScreen (or notice if already logged out)
        for _ in range(8):
            if stop_check and stop_check():
                return "Đã dừng trước khi đăng xuất"
            act = _activity_name(self.mumu.get_current_focus(serial))
            if act in ("OnboardingScreen", "LoginScreen", "RegisterScreen"):
                break
            if act == "ProfileSettingScreen":
                break
            if act == "ProfileScreen":
                self._tap_profile_menu_button(serial)
                self.ui.wait_screen_ready(serial, ("ProfileSettingScreen",), timeout=wait_t, stop_check=stop_check)
                continue
            if act == "NewsfeedScreen":
                self._tap_bottom_tab(serial, "profile")
                self.ui.wait_screen_ready(serial, ("ProfileScreen",), timeout=wait_t, stop_check=stop_check)
                continue
            # Back out of PostDetailScreen, UserProfileScreen, SearchScreen, EditProfileScreen, etc.
            self._tap_back_button(serial)
            time.sleep(poll_s)

        act = _activity_name(self.mumu.get_current_focus(serial))
        _w, h = self.mumu.get_screen_size(serial)
        if act == "ProfileSettingScreen":
            # 2. Scroll to bottom and tap 'Đăng xuất'
            logout_hit = None
            for _ in range(3):
                self.ui.perform_named_swipe(serial, "settings_logout_scroll", duration_ms=220)
                time.sleep(act_delay)
                try:
                    s_xml = self.mumu.dump_ui_xml(serial, timeout=6)
                    logout_hit = _find_node_by_labels(
                        s_xml,
                        ("Đăng xuất",),
                        exact=True,
                        require_clickable=True,
                        min_y=int(round(h * 0.25)),
                        max_y=h,
                    )
                    if logout_hit:
                        break
                except Exception:
                    pass
            if not logout_hit:
                raise MuMuError("Không tìm thấy nút 'Đăng xuất' trong Cài đặt.")
            self.mumu.adb_tap(serial, logout_hit[0][0], logout_hit[0][1])
            time.sleep(act_delay)

            # 3. Confirm 'Đăng xuất' in bottom sheet ('Bạn có chắc chắn muốn đăng xuất không?')
            confirm_hit = self._wait_for_label(
                serial,
                ("Đăng xuất",),
                timeout=6.0,
                require_clickable=True,
                min_y=int(round(h * 0.5625)),
                max_y=h,
                stop_check=stop_check,
            )
            if not confirm_hit:
                raise MuMuError("Không thấy nút xác nhận 'Đăng xuất'.")
            self.mumu.adb_tap(serial, confirm_hit[0][0], confirm_hit[0][1])
            act = self._wait_for_activity(
                serial,
                ("OnboardingScreen", "LoginScreen"),
                timeout=10.0,
                stop_check=stop_check,
            )

        # 4. On OnboardingScreen -> require exact 'Vào làng' button from live XML
        if act == "OnboardingScreen":
            village_hit = self._wait_for_label(
                serial,
                ("Vào làng",),
                timeout=8.0,
                require_clickable=True,
                max_y=h,
                stop_check=stop_check,
            ) or self._wait_for_label(serial, ("Vào làng",), timeout=3.0, max_y=h, stop_check=stop_check)
            if not village_hit:
                raise MuMuError("Không tìm thấy nút 'Vào làng' trên màn hình Onboarding.")
            self.mumu.adb_tap(serial, village_hit[0][0], village_hit[0][1])
            act = self._wait_for_activity(
                serial,
                ("LoginScreen", "RegisterScreen"),
                timeout=8.0,
                stop_check=stop_check,
            )

        # 5. On LoginScreen -> require exact 'Đăng ký' / 'Tạo tài khoản' button from live XML
        if act == "LoginScreen":
            reg_hit = self._wait_for_label(
                serial,
                ("Đăng ký", "Tạo tài khoản"),
                timeout=8.0,
                require_clickable=True,
                min_y=int(round(h * 0.5)),
                max_y=h,
                stop_check=stop_check,
            ) or self._wait_for_label(serial, ("Đăng ký", "Tạo tài khoản"), timeout=3.0, min_y=int(round(h * 0.5)), max_y=h, stop_check=stop_check)
            if not reg_hit:
                raise MuMuError("Không tìm thấy nút 'Đăng ký' / 'Tạo tài khoản' trên màn hình Login.")
            self.mumu.adb_tap(serial, reg_hit[0][0], reg_hit[0][1])
            act = self._wait_for_activity(
                serial,
                ("RegisterScreen",),
                timeout=8.0,
                stop_check=stop_check,
            )

        if act != "RegisterScreen":
            raise MuMuError(f"Chưa về được màn hình Tạo tài khoản (đang ở: {act}).")
        time.sleep(act_delay)
        return "Đã đăng xuất → Vào làng → Mở Tạo tài khoản"

    def run(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        stop_check: Callable[[], bool] | None = None,
        on_step: Callable[[str], None] | None = None,
        *,
        resume_checkpoints: bool = False,
        reset_on_success: bool = True,
    ) -> str:
        """
        Execute unified 6-phase VBAP Smart Macro under Checkpoint persistence, 4-Phase Corn State Machine,
        and strict `HARD_LOGOUT_GUARD` (NEVER logs out unless 20-corn drop is verified!).
        """
        from recovery_runner import RecoveryConfig, RecoveryRunner, StepSpec

        self.mumu.connect(inst)
        serial = inst.serial
        rec_cfg = RecoveryConfig.load()
        runner = RecoveryRunner(self.ui, config=rec_cfg)
        self._last_post_snippet = (cfg.post_text or "").strip().splitlines()[0][:24] if (cfg.post_text or "").strip() else ""

        # Reset & arm Hard Logout Guard at start of account run
        self._can_logout_guard[serial] = False
        self._incomplete_corn_locked_serials.discard(serial)
        self._last_corn_dropped[serial] = 0

        def _on_log(msg: str) -> None:
            if on_step:
                on_step(msg)

        def _is_display_name_done() -> bool:
            scr = self.ui.detect_current_screen(serial)
            return scr in ("NEWSFEED", "PROFILE")

        def _is_post_done() -> bool:
            scr = self.ui.detect_current_screen(serial)
            if scr == "POPUP_TASK_COMPLETE":
                xml = self.mumu.dump_ui_xml(serial, timeout=3, retries=1, compressed=True)
                if "đăng bài" in xml.lower():
                    self.dismiss_overlay_popups(serial, max_wait=1.5, stop_check=stop_check)
                    return True
            return False

        def _is_logout_done() -> bool:
            if not self.can_logout(serial):
                return False
            return self.ui.detect_current_screen(serial, read_xml=False) == "REGISTER"

        steps: list[StepSpec] = [
            StepSpec(
                name="STEP_1_DISPLAY_NAME_DONE",
                action_fn=lambda: self.complete_display_name_onboarding(inst, cfg, stop_check=stop_check),
                expected_screens=("UPDATE_DISPLAY_NAME", "NEWSFEED", "PROFILE", "POPUP_COMPLETE_PROFILE"),
                prev_screens=("REGISTER", "OTP_VERIFY"),
                is_done_check=_is_display_name_done,
            )
        ]

        if cfg.change_avatar:
            steps.append(
                StepSpec(
                    name="STEP_2_AVATAR_DONE",
                    action_fn=lambda: self.change_avatar(inst, cfg, stop_check=stop_check),
                    expected_screens=("PROFILE", "GALLERY_SHEET", "CAMERA_CROP"),
                    prev_screens=("NEWSFEED", "UPDATE_DISPLAY_NAME", "POPUP_COMPLETE_PROFILE"),
                    prev_step_name="STEP_1_DISPLAY_NAME_DONE",
                )
            )

        if cfg.company.strip() or cfg.location.strip():
            steps.append(
                StepSpec(
                    name="STEP_3_PROFILE_EDIT_DONE",
                    action_fn=lambda: self.update_company_and_location(inst, cfg, stop_check=stop_check),
                    expected_screens=("EDIT_PROFILE", "PROFILE_SETTINGS", "PROFILE", "POPUP_TASK_COMPLETE"),
                    prev_screens=("PROFILE",),
                )
            )

        if cfg.create_post and cfg.post_text.strip():
            steps.append(
                StepSpec(
                    name="STEP_4_POST_DONE",
                    action_fn=lambda: self.create_post(inst, cfg, stop_check=stop_check, on_log=_on_log),
                    expected_screens=("NEWSFEED", "COMPOSER_NEW_POST", "GALLERY_SHEET", "POPUP_TASK_COMPLETE"),
                    prev_screens=("PROFILE", "PROFILE_SETTINGS", "EDIT_PROFILE"),
                    is_done_check=_is_post_done,
                    sensitive=True,
                    max_retries=1,
                )
            )

        has_corn_target = bool((cfg.target_user or "").strip() or (cfg.target_post_url or "").strip())
        if cfg.drop_corn and has_corn_target:
            def _run_corn_step() -> str:
                res_txt = self.drop_corn_on_user(inst, cfg, stop_check=stop_check, on_log=_on_log)
                # Ensure can_logout_guard is unlocked even if drop_corn_on_user was monkeypatched in unit tests
                if "Đã thả đủ" in str(res_txt) or f"{cfg.corn_amount}/{cfg.corn_amount}" in str(res_txt):
                    self._can_logout_guard[serial] = True
                    self._last_corn_dropped[serial] = int(cfg.corn_amount or self.settings.get("single_drop_amount", 20))
                return res_txt

            steps.append(
                StepSpec(
                    name="STEP_5_CORN_DONE",
                    action_fn=_run_corn_step,
                    expected_screens=("POST_DETAIL", "USER_PROFILE", "SEARCH", "NEWSFEED", "PROFILE"),
                    prev_screens=("NEWSFEED",),
                    sensitive=True,
                    max_retries=1,
                )
            )

        if cfg.logout_and_recreate:
            steps.append(
                StepSpec(
                    name="STEP_6_LOGOUT_DONE",
                    action_fn=lambda: self.logout_and_open_register(
                        inst,
                        stop_check=stop_check,
                        require_corn_guard=True,
                    ),
                    expected_screens=("REGISTER", "LOGIN", "ONBOARDING", "PROFILE_SETTINGS", "POPUP_LOGOUT_CONFIRM"),
                    prev_screens=("POST_DETAIL", "USER_PROFILE", "SEARCH", "NEWSFEED", "PROFILE"),
                    is_done_check=_is_logout_done,
                    max_retries=2,
                )
            )

        self.last_timings_ms = {}

        def _timed_action(step_name: str, fn: Callable[[], str]) -> Callable[[], str]:
            def _wrapped() -> str:
                t0 = time.monotonic()
                try:
                    return fn()
                finally:
                    dt_ms = (time.monotonic() - t0) * 1000.0
                    self.last_timings_ms[step_name] = round(dt_ms, 1)
                    if on_step:
                        on_step(f"[{inst.name}] ⏱ {step_name}: {dt_ms / 1000.0:.2f}s")

            return _wrapped

        timed_steps = [
            StepSpec(
                name=s.name,
                action_fn=_timed_action(s.name, s.action_fn),
                expected_screens=s.expected_screens,
                prev_screens=s.prev_screens,
                prev_step_name=s.prev_step_name,
                is_done_check=s.is_done_check,
                sensitive=s.sensitive,
                max_retries=s.max_retries,
            )
            for s in steps
        ]

        run_res = runner.run_steps(
            inst,
            timed_steps,
            device_id=inst.name,
            resume=resume_checkpoints,
            reset_on_success=reset_on_success,
            stop_check=stop_check,
            on_log=_on_log,
        )

        if run_res.stopped:
            return "Đã dừng Smart Macro"
        if not run_res.ok:
            if "[BLOCK_LOGOUT]" in (run_res.error_message or ""):
                raise IncompleteCornLogoutBlockedError(
                    run_res.error_message,
                    corn_dropped=self._last_corn_dropped.get(serial, 0),
                    target_amount=int(cfg.corn_amount or self.settings.get("single_drop_amount", 20)),
                    artifacts=run_res.error_artifacts,
                )
            art_dir = (run_res.error_artifacts or {}).get("dir", "")
            suffix = f" (Artifacts: {art_dir})" if art_dir else ""
            raise MuMuError(f"Lỗi tại {run_res.failed_step}: {run_res.error_message}{suffix}")

        # Record verified COMPLETED milestone in data/accounts_tracker.json
        dropped_amt = self._last_corn_dropped.get(serial, 0)
        did_logout = bool(cfg.logout_and_recreate and "STEP_6_LOGOUT_DONE" in run_res.completed_steps)
        if dropped_amt >= int(cfg.corn_amount or self.settings.get("single_drop_amount", 20)):
            self.tracker.record_account(
                device_id=inst.name,
                serial=serial,
                status="COMPLETED",
                logged_out=did_logout,
                corn_dropped=dropped_amt,
                target_amount=int(cfg.corn_amount or self.settings.get("single_drop_amount", 20)),
                phone=cfg.account_phone,
                order_id=cfg.account_order_id,
                display_name=cfg.display_name,
                target_post_url=self._resolve_target_post_url(cfg),
                target_user=cfg.target_user,
                reload_attempts=self._last_reload_attempts.get(serial, 0),
                redo_cycles=self._last_redo_cycles.get(serial, 0),
                note=run_res.outputs.get("STEP_5_CORN_DONE", "COMPLETED"),
            )

        parts = [run_res.outputs.get(s.name, "") for s in steps if run_res.outputs.get(s.name)]
        return " | ".join(parts) if parts else "Smart Macro hoàn tất"

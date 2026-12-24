"""UI-aware Smart Macro for VBAP app (avoids blind coordinates and lag mis-clicks).

Currently automates:
1. Change profile avatar (ProfileScreen -> Đổi ảnh đại diện -> Mở thư viện -> pick photo -> Thêm -> Upload ↑).
2. Edit profile (ProfileSettingScreen -> Thông tin cá nhân -> EditProfileScreen):
   - Select Doanh nghiệp/Tổ chức * (default: 'Doanh Nghiệp Khác').
   - Select Địa danh * (default: 'Hà Nội').
   - Tap 'Lưu' and wait for save confirmation.
"""

from __future__ import annotations

import json
import random
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from mumu_controller import MuMuController, MuMuError, MuMuInstance

DEFAULT_POST_FILE = Path(__file__).resolve().parent / "default_post.txt"
DEFAULT_PERF_CONFIG_PATH = Path(__file__).resolve().parent / "config" / "performance.json"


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
        while left >= tier:
            plan.append(tier)
            left -= tier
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
    corn_amount: int = 20  # 5 | 10 | 20 | 50 | 100
    logout_and_recreate: bool = True


def load_default_post_text(path: Path = DEFAULT_POST_FILE) -> str:
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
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

    def __init__(self, mumu: MuMuController, perf_config_path: str | Path = DEFAULT_PERF_CONFIG_PATH):
        self.mumu = mumu
        self.ui = mumu.ui
        self.perf = load_perf_config(perf_config_path)
        self.last_timings_ms: dict[str, float] = {}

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

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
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
        """Pure selector-based popup dismissal (0 MB screenshot overhead during normal execution)."""
        dismissed: list[str] = []
        poll_s = float(self.perf.get("poll_interval", 0.25))
        deadline = time.monotonic() + max_wait
        while time.monotonic() < deadline:
            if stop_check and stop_check():
                break
            kind = self._check_and_tap_overlay(serial)
            if kind:
                dismissed.append(kind)
                deadline = max(deadline, time.monotonic() + 0.7)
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
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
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
            if act in ("ProfileSettingScreen", "EditProfileScreen"):
                self._tap_back_button(serial)
                self.ui.wait_screen_ready(serial, ("ProfileScreen", "ProfileSettingScreen"), timeout=wait_t, stop_check=stop_check)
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
        tiles: list[tuple[int, int]] = []
        while time.monotonic() < deadline and not tiles:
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
            if cur_val.strip().lower() == target_value.strip().lower():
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
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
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
            if act in ("ProfileSettingScreen", "EditProfileScreen"):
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

    def create_post(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        stop_check: Callable[[], bool] | None = None,
    ) -> str:
        """
        Create & publish a post on VBAP:
        1) Open composer bar ('Đăng gì đó để kiếm thêm bắp nào') on NewsfeedScreen.
        2) Attach gallery photo #N (default: #5) FIRST while keyboard is closed (never triggers ESC/BACK).
        3) Inject full UTF-8 Vietnamese text via MuMuManager `input_text`.
        4) Tap 'Đăng' top-right (807, 152) and wait briefly for upload to start/complete.
        """
        post_text = (cfg.post_text or "").strip()
        if not post_text:
            return "Bỏ qua đăng bài (nội dung trống)"

        serial = inst.serial
        poll_s = float(self.perf.get("poll_interval", 0.25))
        act_delay = float(self.perf.get("action_delay", 0.25))
        if not self._goto_newsfeed(inst, stop_check=stop_check):
            raise MuMuError("Không quay về được trang chủ (NewsfeedScreen) để đăng bài.")

        # Dismiss any stray overlay popup before tapping composer bar
        self.dismiss_overlay_popups(serial, max_wait=min(1.2, float(self.perf.get("overlay_wait_after_task", 2.0))), stop_check=stop_check)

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
            text_already_filled = bool(st0["has_text"])
        else:
            for _attempt in range(4):
                bar_hit = self._wait_for_label(
                    serial,
                    ("Đăng gì đó để kiếm thêm bắp nào", "Đăng gì đó", "kiếm thêm bắp"),
                    exact=False,
                    timeout=3.0,
                    stop_check=stop_check,
                )
                if not bar_hit:
                    self.mumu.adb_swipe(serial, w // 2, int(h * 0.28), w // 2, int(h * 0.85), 240)
                    time.sleep(act_delay)
                    continue
                self.mumu.adb_tap(serial, bar_hit[0][0], bar_hit[0][1])
                c_deadline = time.monotonic() + 2.2
                c_xml = ""
                while time.monotonic() < c_deadline:
                    if stop_check and stop_check():
                        return "Đã dừng đăng bài"
                    try:
                        c_xml = self.mumu.dump_ui_xml(serial, timeout=5, retries=1)
                    except Exception:
                        c_xml = ""
                    if c_xml and ("Bài viết mới" in c_xml or "Nhập nội dung" in c_xml or _find_edit_box(c_xml, max_y=int(h * 0.7))):
                        composer_xml = c_xml
                        composer_opened = True
                        break
                    time.sleep(poll_s)
                if composer_opened:
                    break
                # Dismiss accidentally opened screen safely and retry
                self._tap_back_button(serial, allow_keyevent=True)
                time.sleep(act_delay)
        if not composer_opened:
            raise MuMuError("Không mở được khung 'Bài viết mới' (không thấy nút đăng bài / ô nhập nội dung).")

        # 2-4. Attach gallery photo #N ONLY if not already attached (prevents duplicates on retry)
        if not image_already_attached:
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

            # 3. Pick gallery photo #N strictly from live gallery XML tiles (retry gallery tap ONCE if still on composer)
            target_idx = max(0, int(cfg.post_image_number) - 1)
            deadline = time.monotonic() + 8.0
            t_start = time.monotonic()
            retried_gal = False
            tiles: list[tuple[int, int]] = []
            while time.monotonic() < deadline and not tiles:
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

            # 4. Wait until 'Thêm' button becomes clickable & enabled via 3-tier smart_click
            add_res = self.ui.smart_click(
                inst,
                "gallery.add",
                timeout=6.0,
                allow_hide_keyboard=False,
                expect_gone=True,
                verify_timeout=1.5,
                stop_check=stop_check,
            )
            if not add_res.ok:
                raise MuMuError("Không thấy nút 'Thêm' sáng lên sau khi chọn ảnh đăng bài.")
            time.sleep(max(0.35, act_delay))

        # 5. Locate actual EditText content box in composer XML, inject Vietnamese text, and VERIFY it landed
        # (NEVER call hide_keyboard here — ESC/BACK dismisses the composer bottom sheet!)
        if not text_already_filled:
            after_add_xml = self._safe_dump(serial, retries=3, timeout=8)
            edit_pt = _find_edit_box(after_add_xml, min_y=int(h * 0.10), max_y=int(h * 0.72))
            if not edit_pt:
                raise MuMuError("Không tìm thấy ô nhập nội dung trong khung 'Bài viết mới'.")

            text_confirmed = False
            for _paste_try in range(2):
                if stop_check and stop_check():
                    return "Đã dừng trước khi dán bài viết"
                self.mumu.adb_tap(serial, edit_pt[0], edit_pt[1])
                time.sleep(poll_s)
                self.mumu.input_unicode_text(inst, post_text)

                # Smart-poll until React Native EditText actually reflects the pasted text (prevents clicking 'Đăng' mid-paste)
                verify_deadline = time.monotonic() + 3.5
                while time.monotonic() < verify_deadline:
                    if stop_check and stop_check():
                        return "Đã dừng trước khi bấm Đăng"
                    try:
                        v_xml = self.mumu.dump_ui_xml(serial, timeout=4, retries=1, compressed=False)
                        v_st = _inspect_composer_xml(v_xml, post_text, h)
                        if v_st["has_text"]:
                            text_confirmed = True
                            break
                    except Exception:
                        pass
                    time.sleep(poll_s)
                if text_confirmed:
                    break
            if not text_confirmed:
                raise MuMuError("Đã dán nội dung nhưng ô nhập 'Bài viết mới' chưa nhận được chữ.")
            # Brief settle beat for React Native onChangeText / ScrollView layout before hitting 'Đăng'
            time.sleep(max(0.45, act_delay))

        if stop_check and stop_check():
            return "Đã dừng trước khi bấm Đăng"

        # 6. Verified Publish Loop: tap 'Đăng' (safe lower bounds + blur focus + native Accessibility click)
        #    and STRICTLY verify that 'Bài viết mới' closes or task-complete popup appears (never false-succeed!).
        def _wait_composer_closed(wait_sec: float) -> tuple[bool, dict[str, Any]]:
            deadline = time.monotonic() + wait_sec
            extended_for_upload = False
            last_st: dict[str, Any] = {"is_open": True, "has_task_popup": False}
            while True:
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
                    # If 'Đăng' turned disabled (uploading in progress), NEVER double-click — wait up to +10s!
                    if last_st["publish_disabled"] and not extended_for_upload:
                        extended_for_upload = True
                        deadline = max(deadline, time.monotonic() + 10.0)
                if time.monotonic() >= deadline:
                    return False, last_st
                time.sleep(poll_s)

        published = False
        for pub_attempt in range(1, 5):
            if stop_check and stop_check():
                return "Đã dừng trước khi bấm Đăng"

            # Read fresh composer XML to inspect exact bounds & avoid clicking if already closed/uploading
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
                # Attempt 1: Safe lower-half tap on 'Đăng' (clears top drag-handle overlay y<=144)
                if safe_pt:
                    self.mumu.adb_tap(serial, safe_pt[0], safe_pt[1])
                else:
                    pub_res = self.ui.wait_and_click(
                        inst,
                        "post.publish",
                        timeout=4.0,
                        allow_ratio_fallback=False,
                        stop_check=stop_check,
                    )
                    if not pub_res.ok:
                        raise MuMuError("Không tìm thấy nút 'Đăng' sáng (enabled=true) trong khung 'Bài viết mới'.")
            elif pub_attempt == 2:
                # Attempt 2: Blur EditText focus via neutral header title 'Bài viết mới' (defeats RN keyboardShouldPersistTaps),
                # then tap 'Đăng' at safe lower-half bounds.
                if neutral_pt:
                    self.mumu.adb_tap(serial, neutral_pt[0], neutral_pt[1])
                    time.sleep(max(0.3, act_delay))
                if safe_pt:
                    self.mumu.adb_tap(serial, safe_pt[0], safe_pt[1])
                else:
                    self.ui.wait_and_click(inst, "post.publish", timeout=3.0, allow_ratio_fallback=False, stop_check=stop_check)
            elif pub_attempt == 3:
                # Attempt 3: Direct Android Accessibility click (u2 el.click()) — bypasses touch overlays & ScrollView focus!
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
                # Attempt 4: Blur neutral header + native click fallback + safe tap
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
            raise MuMuError("Đã dán nội dung nhưng bấm 'Đăng' chưa đóng được khung 'Bài viết mới' (bài chưa được đăng).")

        # 7. Wait for 'Chúc mừng! Đăng bài lần đầu tiên' real XML Button desc='Đóng' and dismiss cleanly
        dismissed = self.dismiss_overlay_popups(
            serial,
            max_wait=float(self.perf.get("overlay_wait_after_task", 2.0)),
            stop_check=stop_check,
        )
        note = f"Đã đăng bài + ảnh #{cfg.post_image_number}"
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
            if act in ("ProfileSettingScreen", "EditProfileScreen", "UserProfileScreen"):
                self._tap_back_button(serial)
                self.ui.wait_screen_ready(serial, ("NewsfeedScreen", "ProfileScreen"), timeout=wait_t, stop_check=stop_check)
                continue
            if act == "ProfileScreen":
                self._tap_bottom_tab(serial, "home")
                self.ui.wait_screen_ready(serial, ("NewsfeedScreen",), timeout=wait_t, stop_check=stop_check)
                continue
            if act == "NewsfeedScreen":
                # 3-tier smart_click verifies transition to SearchScreen (auto-escalates u2 -> ADB tap -> ADB swipe 80ms)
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

    def wait_for_corn_balance(
        self,
        inst: MuMuInstance,
        required_amount: int,
        max_retries: int = 5,
        retry_wait: float = 2.0,
        stop_check: Callable[[], bool] | None = None,
    ) -> int | None:
        """
        Navigate to ProfileScreen and pull-to-refresh until 'Tổng số bắp' >= required_amount
        (handles VBAP backend lag crediting the +10/+10 mission rewards).
        Returns latest observed integer balance (or None if unreadable).
        """
        serial = inst.serial
        if not self._goto_profile_screen(inst, stop_check=stop_check):
            return None

        last_balance: int | None = None
        for attempt in range(max_retries + 1):
            if stop_check and stop_check():
                return last_balance
            # Dismiss any delayed mission reward popup before reading balance
            self._check_and_tap_overlay(serial)
            try:
                xml = self.mumu.dump_ui_xml(serial, timeout=6)
                bal = _read_profile_corn_balance(xml)
                if bal is not None:
                    last_balance = bal
                    if bal >= required_amount:
                        return bal
            except Exception:
                pass
            if attempt >= max_retries:
                break
            # Pull-to-refresh on ProfileScreen to force backend corn sync (ratio-based)
            self.ui.perform_named_swipe(serial, "profile_refresh", duration_ms=320)
            time.sleep(retry_wait)
        return last_balance

    def _tap_corn_tier(
        self,
        serial: str,
        corn_pt: tuple[int, int],
        tier: int,
        stop_check: Callable[[], bool] | None = None,
    ) -> bool:
        """Long-press 'Tặng bắp' using configured duration and click exact 'Tặng {tier} bắp' selector."""
        cx, cy = corn_pt
        hold_ms = int(self.perf.get("long_press_duration_ms", 700))
        poll_s = float(self.perf.get("poll_interval", 0.25))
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

    def drop_corn_on_user(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        stop_check: Callable[[], bool] | None = None,
        *,
        skip_pre_balance_check: bool | None = None,
    ) -> str:
        """
        Zero-Miss Exact Corn Delivery (e.g., 20/20 bắp) optimized for speed:
        1) Fast-path skips Newsfeed->Profile->Newsfeed detour when configured (saves ~6-14s).
           Falls back to ProfileScreen balance refresh ONLY if a gift attempt fails for low balance.
        2) Opens SearchScreen directly via `newsfeed.search_button` -> finds `target_user` -> newest post.
        3) Uses `compute_optimal_gift_plan()` (1 single tap for 20 bắp!) and verifies real post counter
           delta (`after_count - before_count`) after every tap.
        4) Deficit top-up loop sends exact missing `k = target - sent_total` within `max_retries`,
           guaranteeing zero undersending and zero oversending.
        """
        target = (cfg.target_user or "").strip()
        if not target:
            return "Bỏ qua thả bắp (chưa nhập tên user)"

        target_amount = int(cfg.corn_amount or self.perf.get("target_amount", 20))
        poll_s = float(self.perf.get("poll_interval", 0.25))
        act_delay = float(self.perf.get("action_delay", 0.25))
        max_retries = max(1, int(self.perf.get("max_retries", 3)))
        refresh_wait = float(self.perf.get("balance_refresh_wait", 1.0))
        tiers = tuple(int(t) for t in (self.perf.get("corn_tiers") or (100, 50, 20, 10, 5)))
        fast_skip = bool(self.perf.get("fast_skip_pre_balance_check", True)) if skip_pre_balance_check is None else bool(skip_pre_balance_check)
        serial = inst.serial
        avail_balance: int | None = None

        if not fast_skip:
            avail_balance = self.wait_for_corn_balance(
                inst,
                required_amount=target_amount,
                max_retries=max_retries,
                retry_wait=refresh_wait,
                stop_check=stop_check,
            )
            if stop_check and stop_check():
                return "Đã dừng trước khi thả bắp"
            if avail_balance is not None and avail_balance < min(tiers):
                return f"Chưa cộng đủ bắp (có {avail_balance}/{target_amount}) → bỏ qua thả bắp"

        def _open_target_post_corn() -> tuple[tuple[int, int], int | None]:
            if not self._goto_search_screen(inst, stop_check=stop_check):
                raise MuMuError("Không mở được màn hình Tìm kiếm (SearchScreen).")
            w_s, h_s = self.mumu.get_screen_size(serial)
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

            prof_act = self.ui.wait_screen_ready(serial, ("UserProfileScreen",), timeout=float(self.perf.get("step_timeout", 12.0)), stop_check=stop_check)
            if prof_act != "UserProfileScreen":
                raise MuMuError(f"Không mở được trang cá nhân của '{target}' (đang ở: {prof_act}).")

            corn_cfg_local = self.ui.selectors.region("corn_bar")
            for _ in range(7):
                if stop_check and stop_check():
                    raise MuMuError("Đã dừng trước khi thả bắp")
                self.ui.perform_named_swipe(serial, "user_post_scroll", duration_ms=240)
                hit_c = self.ui.find_element(serial, "corn.gift_button", timeout=0.6, poll_interval=poll_s, stop_check=stop_check)
                if hit_c is not None:
                    # Single targeted XML read ONLY to capture exact integer counter next to 'Tặng bắp'
                    p_xml = self.mumu.dump_ui_xml(serial, timeout=5, retries=1, compressed=True)
                    cnt = _read_post_corn_count(p_xml, hit_c[1][1], w_s, h_s, corn_cfg_local)
                    return hit_c[1], cnt
            raise MuMuError(f"Không tìm thấy nút 'Tặng bắp' trên bài viết mới nhất của '{target}'.")

        corn_pt, initial_count = _open_target_post_corn()
        current_count = initial_count
        sent_total = 0
        insufficient_words = ("không đủ", "chưa đủ", "số dư không", "not enough", "insufficient")
        w, h = self.mumu.get_screen_size(serial)
        corn_cfg = self.ui.selectors.region("corn_bar")
        refreshed_once = not fast_skip

        def _poll_counter_increase(prev_cnt: int | None, expected_tier: int) -> tuple[str, int | None, int]:
            """Wait briefly for backend counter update & detect popups/insufficient warnings."""
            deadline = time.monotonic() + 2.2
            last_xml = ""
            while True:
                if stop_check and stop_check():
                    return "stopped", prev_cnt, 0
                try:
                    last_xml = self.mumu.dump_ui_xml(serial, timeout=4, retries=1, compressed=True)
                except Exception:
                    return "unknown", prev_cnt, 0
                low_after = last_xml.lower()
                if any(w_err in low_after for w_err in insufficient_words):
                    self._dismiss_popups(serial)
                    return "insufficient", prev_cnt, 0
                # Dismiss any unexpected toast/popup overlay blocking counter reads
                after_cnt = _read_post_corn_count(last_xml, corn_pt[1], w, h, corn_cfg)
                if after_cnt is not None and prev_cnt is not None and after_cnt > prev_cnt:
                    return "ok", after_cnt, after_cnt - prev_cnt
                if prev_cnt is None and f"Tặng {expected_tier} bắp" not in last_xml:
                    return "ok_blind", after_cnt, expected_tier
                if time.monotonic() >= deadline:
                    if f"Tặng {expected_tier} bắp" not in last_xml and prev_cnt is None:
                        return "ok_blind", after_cnt, expected_tier
                    return "no_change", after_cnt, 0
                time.sleep(poll_s)

        # Zero-miss delivery loop with exact deficit top-up (bounded by max_retries)
        for retry_idx in range(max_retries + 1):
            remaining = target_amount - sent_total
            if remaining <= 0:
                break
            if stop_check and stop_check():
                return f"Đã dừng giữa chừng (đã gửi {sent_total}/{target_amount} bắp)"

            plan = compute_optimal_gift_plan(remaining, tiers, max_affordable=avail_balance)
            if not plan:
                break

            made_progress = False
            saw_insufficient = False
            for tier in plan:
                if stop_check and stop_check():
                    return f"Đã dừng giữa chừng (đã gửi {sent_total}/{target_amount} bắp)"
                if sent_total + tier > target_amount:
                    continue
                if not self._tap_corn_tier(serial, corn_pt, tier, stop_check=stop_check):
                    # Popup/toast may have blocked the button -> dismiss and retry on next loop
                    self._dismiss_popups(serial)
                    break

                outcome, new_cnt, delta = _poll_counter_increase(current_count, tier)
                if outcome == "stopped":
                    return f"Đã dừng giữa chừng (đã gửi {sent_total}/{target_amount} bắp)"
                if outcome == "insufficient":
                    saw_insufficient = True
                    # Step down safely using smaller bundle on remaining deficit (without oversending)
                    if tier > min(tiers):
                        smaller = [t for t in tiers if t < tier and t <= (target_amount - sent_total)]
                        if smaller:
                            sub_tier = smaller[0]
                            if self._tap_corn_tier(serial, corn_pt, sub_tier, stop_check=stop_check):
                                sub_out, sub_cnt, sub_delta = _poll_counter_increase(current_count, sub_tier)
                                if sub_out in ("ok", "ok_blind") and sub_delta > 0:
                                    current_count = sub_cnt
                                    sent_total += sub_delta
                                    if avail_balance is not None:
                                        avail_balance = max(0, avail_balance - sub_delta)
                                    made_progress = True
                    break
                if outcome in ("ok", "ok_blind") and delta > 0:
                    current_count = new_cnt
                    sent_total += delta
                    if avail_balance is not None:
                        avail_balance = max(0, avail_balance - delta)
                    made_progress = True
                    if sent_total >= target_amount:
                        break
                    time.sleep(act_delay)
                else:
                    # Anti-oversend guard: re-check counter once after a brief settle before allowing retry tap
                    time.sleep(min(refresh_wait, 0.8))
                    try:
                        recheck_xml = self.mumu.dump_ui_xml(serial, timeout=4, retries=1, compressed=True)
                        recheck_cnt = _read_post_corn_count(recheck_xml, corn_pt[1], w, h, corn_cfg)
                        if recheck_cnt is not None and current_count is not None and recheck_cnt > current_count:
                            delta_r = recheck_cnt - current_count
                            current_count = recheck_cnt
                            sent_total += delta_r
                            if avail_balance is not None:
                                avail_balance = max(0, avail_balance - delta_r)
                            made_progress = True
                            if sent_total >= target_amount:
                                break
                            continue
                    except Exception:
                        pass
                    break

            if sent_total >= target_amount:
                break

            # If insufficient and we skipped the pre-balance detour, do ONE real ProfileScreen sync now
            if saw_insufficient and not refreshed_once and retry_idx < max_retries:
                refreshed_once = True
                avail_balance = self.wait_for_corn_balance(
                    inst,
                    required_amount=max(min(tiers), target_amount - sent_total),
                    max_retries=max(1, max_retries - retry_idx),
                    retry_wait=refresh_wait,
                    stop_check=stop_check,
                )
                if avail_balance is not None and avail_balance < min(tiers):
                    break
                corn_pt, current_count = _open_target_post_corn()
                continue

            if not made_progress and retry_idx < max_retries:
                end_w = time.monotonic() + refresh_wait
                while time.monotonic() < end_w:
                    if stop_check and stop_check():
                        return f"Đã dừng giữa chừng (đã gửi {sent_total}/{target_amount} bắp)"
                    time.sleep(poll_s)

        # Final reconciliation summary (verified counter delta)
        if sent_total >= target_amount:
            cnt_note = f" ({initial_count} → {current_count})" if (initial_count is not None and current_count is not None) else ""
            return f"Đã thả đủ {sent_total}/{target_amount} bắp cho '{target}'{cnt_note}"
        if sent_total > 0:
            return f"Đã thả {sent_total}/{target_amount} bắp cho '{target}' (thiếu {target_amount - sent_total} bắp do chưa đủ số dư)"
        return (
            f"Chưa đủ bắp để tặng (hiện có {avail_balance if avail_balance is not None else '?'}/{target_amount}) "
            "→ bỏ qua thả bắp, sang Đăng xuất"
        )

    def logout_and_open_register(
        self,
        inst: MuMuInstance,
        stop_check: Callable[[], bool] | None = None,
    ) -> str:
        """
        End-of-cycle reset:
        ProfileSettingScreen -> Đăng xuất -> confirm Đăng xuất ->
        OnboardingScreen ('Vào làng') -> LoginScreen ('Đăng ký' / 'Tạo tài khoản') ->
        lands cleanly on RegisterScreen ready for the next account.
        """
        serial = inst.serial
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
            # Back out of UserProfileScreen, SearchScreen, EditProfileScreen, etc.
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
        Execute unified 6-phase VBAP Smart Macro under Checkpoint persistence & 4-tier Recovery:
        STEP_1_DISPLAY_NAME_DONE -> STEP_2_AVATAR_DONE -> STEP_3_PROFILE_EDIT_DONE ->
        STEP_4_POST_DONE (sensitive) -> STEP_5_CORN_DONE (sensitive) -> STEP_6_LOGOUT_DONE.
        """
        from recovery_runner import RecoveryConfig, RecoveryRunner, StepSpec

        self.mumu.connect(inst)
        serial = inst.serial
        rec_cfg = RecoveryConfig.load()
        runner = RecoveryRunner(self.ui, config=rec_cfg)
        self._last_post_snippet = (cfg.post_text or "").strip().splitlines()[0][:24] if (cfg.post_text or "").strip() else ""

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
                    action_fn=lambda: self.create_post(inst, cfg, stop_check=stop_check),
                    expected_screens=("NEWSFEED", "COMPOSER_NEW_POST", "GALLERY_SHEET", "POPUP_TASK_COMPLETE"),
                    prev_screens=("PROFILE", "PROFILE_SETTINGS", "EDIT_PROFILE"),
                    is_done_check=_is_post_done,
                    sensitive=True,
                )
            )

        if cfg.drop_corn and cfg.target_user.strip():
            steps.append(
                StepSpec(
                    name="STEP_5_CORN_DONE",
                    action_fn=lambda: self.drop_corn_on_user(inst, cfg, stop_check=stop_check),
                    expected_screens=("USER_PROFILE", "SEARCH", "NEWSFEED", "PROFILE"),
                    prev_screens=("NEWSFEED",),
                    sensitive=True,
                )
            )

        if cfg.logout_and_recreate:
            steps.append(
                StepSpec(
                    name="STEP_6_LOGOUT_DONE",
                    action_fn=lambda: self.logout_and_open_register(inst, stop_check=stop_check),
                    expected_screens=("REGISTER", "LOGIN", "ONBOARDING", "PROFILE_SETTINGS", "POPUP_LOGOUT_CONFIRM"),
                    prev_screens=("USER_PROFILE", "SEARCH", "NEWSFEED", "PROFILE"),
                    is_done_check=_is_logout_done,
                )
            )

        def _on_log(msg: str) -> None:
            if on_step:
                on_step(msg)

        # Record per-step execution duration (ms) in `self.last_timings_ms` for benchmarking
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
            art_dir = (run_res.error_artifacts or {}).get("dir", "")
            suffix = f" (Artifacts: {art_dir})" if art_dir else ""
            raise MuMuError(f"Lỗi tại {run_res.failed_step}: {run_res.error_message}{suffix}")

        parts = [run_res.outputs.get(s.name, "") for s in steps if run_res.outputs.get(s.name)]
        return " | ".join(parts) if parts else "Smart Macro hoàn tất"

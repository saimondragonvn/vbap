"""UI-aware Smart Macro for VBAP app (avoids blind coordinates and lag mis-clicks).

Currently automates:
1. Change profile avatar (ProfileScreen -> Đổi ảnh đại diện -> Mở thư viện -> pick photo -> Thêm -> Upload ↑).
2. Edit profile (ProfileSettingScreen -> Thông tin cá nhân -> EditProfileScreen):
   - Select Doanh nghiệp/Tổ chức * (default: 'Doanh Nghiệp Khác').
   - Select Địa danh * (default: 'Hà Nội').
   - Tap 'Lưu' and wait for save confirmation.
"""

from __future__ import annotations

import random
import re
import struct
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from mumu_controller import MuMuController, MuMuError, MuMuInstance

DEFAULT_POST_FILE = Path(__file__).resolve().parent / "default_post.txt"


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
    target_user: str = "giahoai"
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
    max_y: int = 2000,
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
        if not (min_y <= cy <= max_y):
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

    for node in root.iter("node"):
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
        candidates = [e for e in edits if 0 < (e[0][1] - label_y) <= 240]
        if candidates:
            candidates.sort(key=lambda e: e[0][1] - label_y)
            return candidates[0]
    if vhint:
        for e in edits:
            if e[1].strip().lower() == vhint:
                return e
    return None


def _find_edit_box(xml_text: str, *, min_y: int = 0, max_y: int = 2000) -> tuple[int, int] | None:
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
        if min_y <= cy <= max_y:
            area = (rect[2] - rect[0]) * (rect[3] - rect[1])
            candidates.append((area, (cx, cy)))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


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

    def __init__(self, mumu: MuMuController):
        self.mumu = mumu
        self.ui = mumu.ui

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
        """Tap 'home' or 'profile' tab using live full XML (returns exact tab labels in ~0.1-0.5s via u2)."""
        w, h = self.mumu.get_screen_size(serial)
        try:
            xml = self.mumu.dump_ui_xml(serial, timeout=7, retries=2, compressed=False)
            pt = _find_bottom_tab_point(xml, which, w, h)
            if pt:
                self.mumu.adb_tap(serial, pt[0], pt[1])
                return
        except Exception:
            pass
        # Last resort only when RN Newsfeed overlays omit the tab bar from AccessibilityNodeInfo
        fb_key = "nav.home_tab" if which == "home" else "nav.profile_tab"
        fb = self.ui.selectors.fallback_ratio(fb_key)
        if fb:
            self.ui.tap_ratio(serial, fb[0], fb[1])
            return
        raise MuMuError(f"Không tìm thấy tab '{which}' và thiếu fallback_ratio '{fb_key}'.")

    def _tap_profile_menu_button(self, serial: str, timeout: float = 5.0) -> None:
        """Locate and tap the '...' settings menu icon on ProfileScreen via live full XML (waits & scrolls up if needed)."""
        w, h = self.mumu.get_screen_size(serial)
        deadline = time.monotonic() + timeout
        scrolled_up = False
        while time.monotonic() < deadline:
            try:
                xml = self.mumu.dump_ui_xml(serial, timeout=6, retries=1, compressed=False)
                hit = _find_node_by_labels(
                    xml,
                    ("Cài đặt", "Tùy chọn", "Menu", "Khác", "Thêm"),
                    exact=False,
                    require_clickable=True,
                    min_y=int(h * 0.15),
                    max_y=int(h * 0.50),
                )
                if hit:
                    self.mumu.adb_tap(serial, hit[0][0], hit[0][1])
                    return
                pt = _find_clickable_in_rect(
                    xml,
                    int(w * 0.78),
                    int(h * 0.25),
                    w,
                    int(h * 0.45),
                    prefer="right",
                )
                if pt:
                    self.mumu.adb_tap(serial, pt[0], pt[1])
                    return
                if not scrolled_up and (deadline - time.monotonic()) < (timeout * 0.55):
                    scrolled_up = True
                    self.mumu.adb_swipe(serial, w // 2, int(h * 0.30), w // 2, int(h * 0.80), 250)
                    time.sleep(0.35)
                    continue
            except Exception:
                pass
            time.sleep(0.2)
        raise MuMuError("Không tìm thấy nút menu cài đặt ('...') trên trang Hồ sơ.")

    def _dismiss_popups(self, serial: str) -> bool:
        # 1. Lightweight XML selector check first (zero screenshot memory allocation!)
        labels = self.ui.selectors.popup_labels()
        try:
            xml = self.mumu.dump_ui_xml(serial, timeout=4, retries=1)
            _w, h = self.mumu.get_screen_size(serial)
            hit = _find_node_by_labels(xml, labels, exact=True, min_y=int(round(h * 0.125)), max_y=h)
            if hit:
                (x, y), _lbl, _ = hit
                self.mumu.adb_tap(serial, x, y)
                time.sleep(0.35)
                return True
        except Exception:
            pass
        # 2. Single-shot ratio-based RGBA fallback only when animated overlay omitted XML nodes
        return bool(self._check_and_tap_overlay(serial))

    def _detect_overlay_popup(self, serial: str) -> str | None:
        """
        Single-shot resolution-independent raw RGBA classifier for VBAP's animated overlays
        where Accessibility XML is missing. Coordinates come from `config/selectors.json` ratios
        and the raw buffer is freed immediately to keep RAM usage low on 8GB PCs.
        Returns: 'task_complete' | 'complete_profile' | None
        """
        raw: bytes = b""
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                [self.mumu.adb_path, "-s", serial, "exec-out", "screencap"],
                capture_output=True,
                timeout=6,
                creationflags=creationflags,
            )
            raw = proc.stdout
            if proc.returncode != 0 or len(raw) < 16:
                return None
            w, h, _fmt = struct.unpack_from("<III", raw, 0)
            if w <= 0 or h <= 0:
                return None
            expected_rgba = w * h * 4
            if len(raw) == 16 + expected_rgba:
                hdr = 16
            elif len(raw) == 12 + expected_rgba:
                hdr = 12
            else:
                return None

            def px_ratio(pt_ratio: list[float] | tuple[float, float]) -> tuple[int, int, int]:
                x = max(0, min(w - 1, int(round(w * float(pt_ratio[0])))))
                y = max(0, min(h - 1, int(round(h * float(pt_ratio[1])))))
                i = hdr + (y * w + x) * 4
                return raw[i], raw[i + 1], raw[i + 2]

            tc = self.ui.selectors.overlay_probe("task_complete")
            if tc:
                tl = px_ratio(tc["corner_left"])
                tr = px_ratio(tc["corner_right"])
                p_orange = px_ratio(tc["orange_btn"])
                p_gray = px_ratio(tc["gray_btn"])
                if (
                    max(tl) < 55
                    and max(tr) < 55
                    and p_orange[0] > 210
                    and 75 <= p_orange[1] <= 215
                    and p_orange[2] < 65
                    and 45 <= p_gray[0] <= 115
                    and abs(p_gray[0] - p_gray[2]) < 25
                ):
                    return "task_complete"

            cp = self.ui.selectors.overlay_probe("complete_profile")
            if cp:
                tl = px_ratio(cp["corner_left"])
                tr = px_ratio(cp["corner_right"])
                p_blue = px_ratio(cp["blue_btn"])
                p_wleft = px_ratio(cp["white_left"])
                p_wright = px_ratio(cp["white_right"])
                p_wbelow = px_ratio(cp["white_below"])
                avg_tl = (tl[0] + tl[1] + tl[2]) / 3.0
                avg_tr = (tr[0] + tr[1] + tr[2]) / 3.0
                if (
                    35 <= avg_tl <= 165
                    and 35 <= avg_tr <= 165
                    and p_blue[0] < 120
                    and 95 <= p_blue[1] <= 200
                    and p_blue[2] > 200
                    and min(p_wleft) > 220
                    and min(p_wright) > 220
                    and min(p_wbelow) > 220
                ):
                    return "complete_profile"
        except Exception:
            return None
        finally:
            del raw
        return None

    def _check_and_tap_overlay(self, serial: str) -> str | None:
        kind = self._detect_overlay_popup(serial)
        if kind in ("task_complete", "complete_profile"):
            probe = self.ui.selectors.overlay_probe(kind) or {}
            ratio = probe.get("dismiss_ratio")
            if isinstance(ratio, (list, tuple)) and len(ratio) == 2:
                self.ui.tap_ratio(serial, float(ratio[0]), float(ratio[1]))
            else:
                fb_key = "overlay.task_complete_dismiss" if kind == "task_complete" else "overlay.complete_profile_skip"
                fb = self.ui.selectors.fallback_ratio(fb_key)
                if fb:
                    self.ui.tap_ratio(serial, fb[0], fb[1])
            time.sleep(0.55)
            return kind
        return None

    def dismiss_overlay_popups(
        self,
        serial: str,
        max_wait: float = 2.8,
        stop_check: Callable[[], bool] | None = None,
        rgba_poll_interval: float = 0.9,
    ) -> list[str]:
        """
        RAM-conscious popup dismissal at transition checkpoints:
        - Checks lightweight XML selectors first (no screenshot allocation).
        - Throttles raw RGBA screencap fallback to >= 0.9s intervals (5x less CPU/RAM than 0.18s loops).
        """
        dismissed: list[str] = []
        deadline = time.monotonic() + max_wait
        next_rgba_at = 0.0
        labels = ("Bỏ qua", "Đóng", "Để sau", "Đã hiểu")
        while time.monotonic() < deadline:
            if stop_check and stop_check():
                break
            # Fast XML check first (~40ms, ~35KB)
            try:
                hit = self.ui.find_element(serial, [{"text": l} for l in labels] + [{"description": l} for l in labels], timeout=0.0)
                if hit is not None:
                    _el, pt, lbl, _is_x = hit
                    self.mumu.adb_tap(serial, pt[0], pt[1])
                    dismissed.append(f"xml:{lbl}")
                    deadline = max(deadline, time.monotonic() + 0.7)
                    time.sleep(0.35)
                    continue
            except Exception:
                pass
            now = time.monotonic()
            if now >= next_rgba_at:
                kind = self._check_and_tap_overlay(serial)
                next_rgba_at = time.monotonic() + max(0.5, float(rgba_poll_interval))
                if kind:
                    dismissed.append(kind)
                    deadline = max(deadline, time.monotonic() + 0.8)
                    continue
            time.sleep(0.25)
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
            next_res = self.ui.wait_and_click(
                inst,
                "onboarding.continue",
                timeout=5.0,
                allow_ratio_fallback=False,
            )
            if not next_res.ok:
                raise MuMuError(next_res.message or "Không tìm thấy nút 'Tiếp tục' trên UpdateDisplayNameScreen.")
            parts.append(f"Đặt tên='{name}' → Tiếp tục")

            # Wait for NewsfeedScreen transition after submitting display name
            self._wait_for_activity(serial, ("NewsfeedScreen", "ProfileScreen"), timeout=10.0, stop_check=stop_check)
            time.sleep(0.8)

        # Wait reliably for 'Hoàn thiện hồ sơ của bạn' popup to fade in (can take 2-5s on fresh account!)
        dismissed = self.dismiss_overlay_popups(serial, max_wait=6.5 if parts else 1.8, stop_check=stop_check)
        # Double-check popup truly closed before continuing to ProfileScreen
        if dismissed:
            for _ in range(3):
                if self._check_and_tap_overlay(serial):
                    time.sleep(0.4)
                else:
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
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stop_check and stop_check():
                return ""
            act = _activity_name(self.mumu.get_current_focus(serial))
            if act in targets:
                return act
            time.sleep(0.15)
        return _activity_name(self.mumu.get_current_focus(serial))

    def _wait_for_label(
        self,
        serial: str,
        labels: tuple[str, ...],
        *,
        timeout: float = 10.0,
        require_clickable: bool = False,
        exact: bool = True,
        min_y: int = 0,
        max_y: int = 2000,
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
            time.sleep(0.15)
        return None

    def _goto_profile_screen(
        self,
        inst: MuMuInstance,
        stop_check: Callable[[], bool] | None = None,
    ) -> bool:
        serial = inst.serial
        for _ in range(4):
            if stop_check and stop_check():
                return False
            act = _activity_name(self.mumu.get_current_focus(serial))
            if act == "ProfileScreen":
                return True
            if act in ("ProfileSettingScreen", "EditProfileScreen"):
                self._tap_back_button(serial)
                time.sleep(0.45)
                continue
            if act == "NewsfeedScreen":
                # Guard: if 'Hoàn thiện hồ sơ' popup arrived late, dismiss it BEFORE tapping Hồ sơ tab!
                if self._check_and_tap_overlay(serial):
                    time.sleep(0.45)
                    continue
                self._tap_bottom_tab(serial, "profile")
                time.sleep(0.75)
                continue
            # Handle popups or unknown transitional screens
            if not self._dismiss_popups(serial):
                time.sleep(0.35)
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
        btn_avt = self._wait_for_label(serial, ("Đổi ảnh đại diện",), timeout=6.0, stop_check=stop_check)
        if not btn_avt:
            w, h = self.mumu.get_screen_size(serial)
            self.mumu.adb_swipe(serial, w // 2, int(h * 0.30), w // 2, int(h * 0.80), 250)
            time.sleep(0.4)
            btn_avt = self._wait_for_label(serial, ("Đổi ảnh đại diện",), timeout=6.0, stop_check=stop_check)
        if not btn_avt:
            raise MuMuError("Không tìm thấy nút 'Đổi ảnh đại diện' trên trang Hồ sơ.")
        self.mumu.adb_tap(serial, btn_avt[0][0], btn_avt[0][1])
        time.sleep(0.35)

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
                time.sleep(0.25)

        if not tiles:
            # Handle runtime storage permission dialog if first time
            if self._dismiss_popups(serial):
                time.sleep(0.8)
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
        time.sleep(0.25)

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
        time.sleep(0.75)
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
        time.sleep(0.4)
        return f"Đã đổi ảnh đại diện ({pick_desc})"

    def _goto_edit_profile(
        self,
        inst: MuMuInstance,
        stop_check: Callable[[], bool] | None = None,
    ) -> bool:
        serial = inst.serial
        for _ in range(5):
            if stop_check and stop_check():
                return False
            act = _activity_name(self.mumu.get_current_focus(serial))
            if act == "EditProfileScreen":
                return True
            if act == "ProfileSettingScreen":
                hit = self._wait_for_label(serial, ("Thông tin cá nhân",), timeout=7.0, stop_check=stop_check)
                if not hit:
                    raise MuMuError("Không tìm thấy nút 'Thông tin cá nhân' trong Cài đặt.")
                self.mumu.adb_tap(serial, hit[0][0], hit[0][1])
                time.sleep(0.8)
                continue
            if act == "ProfileScreen":
                self._tap_profile_menu_button(serial)
                time.sleep(0.8)
                continue
            if act == "NewsfeedScreen":
                self._tap_bottom_tab(serial, "profile")
                time.sleep(0.9)
                continue
            if not self._dismiss_popups(serial):
                time.sleep(0.6)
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

            # Only treat picker modal as open when the modal HEADER sits at top (max_y=260, not EditText placeholder!)
            modal_title_hit = _find_node_by_labels(cur_xml, (modal_title,), exact=False, max_y=260)
            if modal_title_hit and "design_bottom_sheet" in cur_xml:
                modal_xml = cur_xml
            else:
                self.mumu.adb_tap(serial, fx, fy)
                title_hit = self._wait_for_label(
                    serial,
                    (modal_title,),
                    timeout=7.0,
                    exact=False,
                    max_y=260,
                    stop_check=stop_check,
                )
                if not title_hit:
                    if attempt == 0:
                        time.sleep(0.4)
                        continue
                    raise MuMuError(f"Không mở được danh sách '{modal_title}'.")
                modal_xml = title_hit[2]

            # Wait briefly for async API items inside picker modal to populate (u2 reads in ~0.1s!)
            opt = _find_node_by_labels(
                modal_xml,
                (target_value,),
                exact=True,
                require_clickable=True,
                min_y=300,
            ) or _find_node_by_labels(
                modal_xml,
                (target_value,),
                exact=True,
                min_y=300,
            )
            if not opt:
                wait_hit = self._wait_for_label(
                    serial,
                    (target_value,),
                    timeout=3.5,
                    exact=True,
                    min_y=300,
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
                    time.sleep(0.25)
                    self.mumu.input_unicode_text(inst, target_value)
                    time.sleep(0.7)
                    # NEVER call hide_keyboard_if_shown inside a VBAP bottom sheet — ESC/BACK dismisses the modal!
                    opt_hit = self._wait_for_label(
                        serial,
                        (target_value,),
                        timeout=5.0,
                        exact=False,
                        min_y=300,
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
                time.sleep(0.3)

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
            time.sleep(0.45)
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
            time.sleep(0.45)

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
        for _ in range(5):
            if stop_check and stop_check():
                return False
            act = _activity_name(self.mumu.get_current_focus(serial))
            if act == "NewsfeedScreen":
                return True
            if act in ("ProfileSettingScreen", "EditProfileScreen"):
                self._tap_back_button(serial)
                time.sleep(0.7)
                continue
            if act == "ProfileScreen":
                self._tap_bottom_tab(serial, "home")
                time.sleep(1.0)
                continue
            if not self._dismiss_popups(serial):
                time.sleep(0.6)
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
        if not self._goto_newsfeed(inst, stop_check=stop_check):
            raise MuMuError("Không quay về được trang chủ (NewsfeedScreen) để đăng bài.")

        # Dismiss any stray overlay popup before tapping composer bar
        self.dismiss_overlay_popups(serial, max_wait=1.2, stop_check=stop_check)

        # 1. Reuse 'Bài viết mới' (or gallery opened from it) if already open; else open composer bar via XML
        w, h = self.mumu.get_screen_size(serial)
        gal_cfg = self.ui.selectors.region("gallery_tile")
        composer_xml = ""
        composer_opened = False
        gallery_already_open = False
        cur0 = self._safe_dump(serial, retries=2, timeout=7)
        if _find_gallery_tiles(cur0, w, h, gal_cfg) and "Gần đây" in cur0:
            gallery_already_open = True
            composer_opened = True
        elif "design_bottom_sheet" in cur0 and ("Bài viết mới" in cur0 or "Nhập nội dung" in cur0):
            composer_xml = cur0
            composer_opened = True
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
                    time.sleep(0.55)
                    continue
                self.mumu.adb_tap(serial, bar_hit[0][0], bar_hit[0][1])
                time.sleep(0.95)
                try:
                    c_xml = self._safe_dump(serial, retries=2, timeout=7)
                except MuMuError:
                    continue
                if "Bài viết mới" in c_xml or "Nhập nội dung" in c_xml or _find_edit_box(c_xml, max_y=int(h * 0.7)):
                    composer_xml = c_xml
                    composer_opened = True
                    break
                # Dismiss accidentally opened screen safely and retry
                self._tap_back_button(serial, allow_keyevent=True)
                time.sleep(0.5)
        if not composer_opened:
            raise MuMuError("Không mở được khung 'Bài viết mới' (không thấy nút đăng bài / ô nhập nội dung).")

        # 2. Tap gallery photo icon at bottom toolbar BEFORE keyboard opens (NEVER match the wide hint banner '60 ký tự, 1 ảnh'!)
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
            time.sleep(0.75)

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
                    time.sleep(0.75)
                    continue
            except Exception:
                pass
            if not tiles:
                time.sleep(0.2)
        if not tiles:
            raise MuMuError("Không tải được lưới ảnh trong thư viện khi đăng bài.")
        safe_idx = min(target_idx, len(tiles) - 1)
        pick_pt = tiles[safe_idx]
        self.mumu.adb_tap(serial, pick_pt[0], pick_pt[1])
        time.sleep(0.3)

        # 4. Wait until 'Thêm' button becomes clickable in live XML
        add_hit = self._wait_for_label(
            serial,
            ("Thêm",),
            timeout=6.0,
            require_clickable=True,
            stop_check=stop_check,
        )
        if not add_hit:
            raise MuMuError("Không thấy nút 'Thêm' sáng lên sau khi chọn ảnh đăng bài.")
        self.mumu.adb_tap(serial, add_hit[0][0], add_hit[0][1])
        time.sleep(0.65)

        # 5. Locate actual EditText content box in composer XML and inject Vietnamese text
        # (NEVER call hide_keyboard here — ESC/BACK dismisses the composer bottom sheet!)
        after_add_xml = self._safe_dump(serial, retries=3, timeout=8)
        edit_pt = _find_edit_box(after_add_xml, min_y=int(h * 0.10), max_y=int(h * 0.72))
        if not edit_pt:
            raise MuMuError("Không tìm thấy ô nhập nội dung trong khung 'Bài viết mới'.")
        self.mumu.adb_tap(serial, edit_pt[0], edit_pt[1])
        time.sleep(0.22)
        self.mumu.input_unicode_text(inst, post_text)
        # Give app enough time to validate >=60 chars + hashtag + photo so 'Đăng' enables cleanly
        time.sleep(1.1)

        if stop_check and stop_check():
            return "Đã dừng trước khi bấm Đăng"

        # 6. Locate enabled 'Đăng' button from live XML (never blind coordinates)
        post_hit = self._wait_for_label(
            serial,
            ("Đăng",),
            timeout=5.0,
            exact=True,
            require_clickable=True,
            max_y=int(h * 0.24),
            stop_check=stop_check,
        ) or self._wait_for_label(
            serial,
            ("Đăng",),
            timeout=2.0,
            exact=True,
            max_y=int(h * 0.24),
            stop_check=stop_check,
        )
        if not post_hit:
            raise MuMuError("Không tìm thấy nút 'Đăng' trong khung 'Bài viết mới'.")
        self.mumu.adb_tap(serial, post_hit[0][0], post_hit[0][1])
        time.sleep(1.4)
        # If task-complete popup didn't appear and composer still shows 'Bài viết mới', tap fresh 'Đăng' once more
        if not self._detect_overlay_popup(serial):
            try:
                chk_xml = self.mumu.dump_ui_xml(serial, timeout=4, retries=1)
                if "Bài viết mới" in chk_xml:
                    retry_hit = _find_node_by_labels(chk_xml, ("Đăng",), exact=True, max_y=int(h * 0.22))
                    if retry_hit:
                        self.mumu.adb_tap(serial, retry_hit[0][0], retry_hit[0][1])
                        time.sleep(1.4)
            except Exception:
                pass

        # 7. Dismiss 'Chúc mừng! Đăng bài lần đầu tiên (+10 bắp)' gray cancel button (450, 1515)
        dismissed = self.dismiss_overlay_popups(serial, max_wait=2.8, stop_check=stop_check)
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
        for _ in range(5):
            if stop_check and stop_check():
                return False
            act = _activity_name(self.mumu.get_current_focus(serial))
            if act == "SearchScreen":
                return True
            if act in ("ProfileSettingScreen", "EditProfileScreen", "UserProfileScreen"):
                self._tap_back_button(serial)
                time.sleep(0.7)
                continue
            if act == "ProfileScreen":
                self._tap_bottom_tab(serial, "home")
                time.sleep(0.9)
                continue
            if act == "NewsfeedScreen":
                w, h = self.mumu.get_screen_size(serial)
                self.mumu.adb_swipe(serial, w // 2, int(h * 0.28), w // 2, int(h * 0.80), 220)
                time.sleep(0.5)
                search_pt: tuple[int, int] | None = None
                try:
                    n_xml = self.mumu.dump_ui_xml(serial, timeout=7, retries=2, compressed=False)
                    s_hit = _find_node_by_labels(
                        n_xml,
                        ("Tìm kiếm", "Tìm", "Search"),
                        exact=False,
                        require_clickable=True,
                        max_y=int(h * 0.16),
                    )
                    if s_hit:
                        search_pt = s_hit[0]
                    else:
                        search_pt = _find_clickable_in_rect(
                            n_xml,
                            int(w * 0.65),
                            int(h * 0.03),
                            int(w * 0.90),
                            int(h * 0.14),
                            prefer="left",
                        )
                except Exception:
                    pass
                if not search_pt:
                    raise MuMuError("Không tìm thấy nút Tìm kiếm trên thanh tiêu đề trang chủ.")
                self.mumu.adb_tap(serial, search_pt[0], search_pt[1])
                time.sleep(0.9)
                continue
            if not self._dismiss_popups(serial):
                time.sleep(0.6)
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
        """Long-press 'Tặng bắp' and tap 'Tặng {tier} bắp'."""
        cx, cy = corn_pt
        self.mumu.adb_swipe(serial, cx, cy, cx, cy, 750)
        time.sleep(0.35)
        target_label = f"Tặng {tier} bắp"
        amt_hit = self._wait_for_label(
            serial,
            (target_label,),
            timeout=4.5,
            require_clickable=True,
            stop_check=stop_check,
        ) or self._wait_for_label(
            serial,
            (str(tier),),
            timeout=1.5,
            exact=True,
            stop_check=stop_check,
        )
        if not amt_hit:
            return False
        self.mumu.adb_tap(serial, amt_hit[0][0], amt_hit[0][1])
        time.sleep(0.75)
        return True

    def drop_corn_on_user(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        stop_check: Callable[[], bool] | None = None,
    ) -> str:
        """
        1) Sync corn balance on ProfileScreen (pull-to-refresh if backend lagged crediting +20 bắp).
        2) Search for target_user -> open profile -> scroll to newest post.
        3) Long-press 'Tặng bắp' -> tap 'Tặng {amount} bắp' -> verify counter increased;
           if insufficient corn after retry, safely step down to largest affordable tier (10 / 5)
           or skip gracefully so Phase [6/6] Logout still runs cleanly.
        """
        target = (cfg.target_user or "").strip()
        if not target:
            return "Bỏ qua thả bắp (chưa nhập tên user)"

        desired_amount = int(cfg.corn_amount)
        serial = inst.serial

        # 0. Wait/refresh for backend corn credit BEFORE searching target user
        avail_balance = self.wait_for_corn_balance(
            inst,
            required_amount=desired_amount,
            max_retries=5,
            retry_wait=2.0,
            stop_check=stop_check,
        )
        if stop_check and stop_check():
            return "Đã dừng trước khi thả bắp"

        # If after 5 refreshes account still has < 5 bắp, skip gracefully instead of crashing Logout
        if avail_balance is not None and avail_balance < 5:
            return f"Chưa cộng đủ bắp (có {avail_balance}/{desired_amount}) → bỏ qua thả bắp"

        # Choose candidate tiers to try: desired first, then smaller affordable tiers as safe fallback
        all_tiers = (100, 50, 20, 10, 5)
        if avail_balance is not None and avail_balance < desired_amount:
            tiers_to_try = [t for t in all_tiers if t <= avail_balance]
            if not tiers_to_try:
                return f"Chưa đủ bắp (có {avail_balance}/{desired_amount}) → bỏ qua thả bắp"
        else:
            tiers_to_try = [desired_amount] + [t for t in all_tiers if t < desired_amount]

        if not self._goto_search_screen(inst, stop_check=stop_check):
            raise MuMuError("Không mở được màn hình Tìm kiếm (SearchScreen).")

        # 1. Focus Search EditText 'Tìm kiếm' strictly via live XML
        w, h = self.mumu.get_screen_size(serial)
        search_xml = self._safe_dump(serial)
        s_pt = _find_search_input(search_xml)
        if not s_pt:
            s_node = _find_node_by_labels(search_xml, ("Tìm kiếm",), exact=False, max_y=int(round(h * 0.16)))
            s_pt = s_node[0] if s_node else None
        if not s_pt:
            raise MuMuError("Không tìm thấy ô nhập 'Tìm kiếm' trên màn hình SearchScreen.")
        sx, sy = s_pt
        self.mumu.adb_tap(serial, sx, sy)
        time.sleep(0.2)
        self.mumu.input_unicode_text(inst, target)
        time.sleep(0.2)
        self.mumu._adb(["shell", "input", "keyevent", "66"], serial=serial)  # Enter / Search
        time.sleep(0.75)

        # 2. Find matching user row in search results
        res_xml = self._safe_dump(serial)
        min_res_y = int(round(h * 0.18125))
        user_row = _find_node_by_labels(
            res_xml,
            (target,),
            exact=False,
            require_clickable=True,
            min_y=min_res_y,
            max_y=h,
        ) or _find_node_by_labels(
            res_xml,
            (target,),
            exact=True,
            min_y=min_res_y,
            max_y=h,
        )
        if not user_row:
            raise MuMuError(f"Không tìm thấy người dùng '{target}' trong kết quả tìm kiếm.")
        self.mumu.adb_tap(serial, user_row[0][0], user_row[0][1])

        # 3. Wait for UserProfileScreen
        prof_act = self._wait_for_activity(serial, ("UserProfileScreen",), timeout=8.0, stop_check=stop_check)
        if prof_act != "UserProfileScreen":
            raise MuMuError(f"Không mở được trang cá nhân của '{target}' (đang ở: {prof_act}).")
        time.sleep(0.45)

        # 4. Scroll down until 'Tặng bắp' button of the newest post appears in safe middle zone
        corn_cfg = self.ui.selectors.region("corn_bar")
        corn_pt: tuple[int, int] | None = None
        before_count: int | None = None
        for _ in range(7):
            if stop_check and stop_check():
                return "Đã dừng trước khi thả bắp"
            self.ui.perform_named_swipe(serial, "user_post_scroll", duration_ms=280)
            time.sleep(0.42)
            try:
                p_xml = self.mumu.dump_ui_xml(serial, timeout=6)
                hit = _find_node_by_labels(
                    p_xml,
                    ("Tặng bắp",),
                    exact=True,
                    require_clickable=True,
                    min_y=int(round(h * 0.1375)),
                    max_y=int(round(h * 0.9125)),
                )
                if hit:
                    corn_pt = hit[0]
                    before_count = _read_post_corn_count(p_xml, corn_pt[1], w, h, corn_cfg)
                    break
            except Exception:
                pass

        if not corn_pt:
            raise MuMuError(f"Không tìm thấy nút 'Tặng bắp' trên bài viết mới nhất của '{target}'.")

        # 5. Try desired tier (retry once on lag/insufficient), then step down to affordable tier if needed
        insufficient_words = ("không đủ", "chưa đủ", "số dư không", "not enough", "insufficient")
        for idx, tier in enumerate(tiers_to_try):
            attempts = 2 if idx == 0 else 1
            for att in range(attempts):
                if stop_check and stop_check():
                    return "Đã dừng trước khi thả bắp"
                if not self._tap_corn_tier(serial, corn_pt, tier, stop_check=stop_check):
                    break
                # Verify corn drop actually went through
                try:
                    after_xml = self.mumu.dump_ui_xml(serial, timeout=6)
                except Exception:
                    return f"Đã thả {tier} bắp cho '{target}'"

                low_after = after_xml.lower()
                saw_error = any(w_err in low_after for w_err in insufficient_words)
                after_count = _read_post_corn_count(after_xml, corn_pt[1], w, h, corn_cfg)

                # Dismiss any alert dialog ('OK'/'Đóng') before retrying
                if saw_error:
                    self._dismiss_popups(serial)

                if (after_count is not None and before_count is not None and after_count > before_count):
                    suffix = ""
                    if tier != desired_amount:
                        suffix = f" (app mới cộng {avail_balance or tier}/{desired_amount} bắp)"
                    return f"Đã thả {tier} bắp cho '{target}'{suffix} ({before_count} → {after_count})"

                if not saw_error and f"Tặng {tier} bắp" not in after_xml:
                    suffix = f" (app mới cộng {avail_balance or tier}/{desired_amount} bắp)" if tier != desired_amount else ""
                    return f"Đã thả {tier} bắp cho '{target}'{suffix}"

                # Likely backend lag crediting corn -> wait briefly and retry
                if att == 0 and attempts > 1:
                    time.sleep(2.2)

        return (
            f"Chưa đủ bắp để tặng (hiện có {avail_balance if avail_balance is not None else '?'}/{desired_amount}) "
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
                time.sleep(0.5)
                continue
            if act == "NewsfeedScreen":
                self._tap_bottom_tab(serial, "profile")
                time.sleep(0.55)
                continue
            # Back out of UserProfileScreen, SearchScreen, EditProfileScreen, etc.
            self._tap_back_button(serial)
            time.sleep(0.45)

        act = _activity_name(self.mumu.get_current_focus(serial))
        _w, h = self.mumu.get_screen_size(serial)
        if act == "ProfileSettingScreen":
            # 2. Scroll to bottom and tap 'Đăng xuất'
            logout_hit = None
            for _ in range(3):
                self.ui.perform_named_swipe(serial, "settings_logout_scroll", duration_ms=240)
                time.sleep(0.35)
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
            time.sleep(0.4)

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
        time.sleep(0.4)
        return "Đã đăng xuất → Vào làng → Mở Tạo tài khoản"

    def run(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        stop_check: Callable[[], bool] | None = None,
        on_step: Callable[[str], None] | None = None,
    ) -> str:
        """
        Execute unified 6-phase VBAP Smart Macro:
        1) Set display name (UpdateDisplayNameScreen) + 'Tiếp tục' + skip 'Hoàn thiện hồ sơ' ('Bỏ qua')
        2) Change Avatar
        3) Company & Location + 'Lưu' + dismiss 'Chúc mừng!' task popup (gray button)
        4) Post poem + photo #N + dismiss 'Chúc mừng!' task popup (gray button)
        5) Search target user & drop N corn on newest post
        6) Logout -> Vào làng -> Tạo tài khoản (RegisterScreen)
        """
        self.mumu.connect(inst)
        results: list[str] = []

        try:
            if on_step:
                on_step("Smart Macro [1/6]: Đặt tên & bỏ qua menu hồ sơ...")
            results.append(self.complete_display_name_onboarding(inst, cfg, stop_check=stop_check))

            if stop_check and stop_check():
                return "Đã dừng Smart Macro"

            if cfg.change_avatar:
                if on_step:
                    on_step("Smart Macro [2/6]: Đang đổi ảnh đại diện...")
                results.append(self.change_avatar(inst, cfg, stop_check=stop_check))

            if stop_check and stop_check():
                return "Đã dừng Smart Macro"

            if cfg.company.strip() or cfg.location.strip():
                if on_step:
                    on_step("Smart Macro [3/6]: Chọn doanh nghiệp, địa điểm & Lưu...")
                results.append(self.update_company_and_location(inst, cfg, stop_check=stop_check))

            if stop_check and stop_check():
                return "Đã dừng Smart Macro"

            if cfg.create_post and cfg.post_text.strip():
                if on_step:
                    on_step(f"Smart Macro [4/6]: Đăng bài + ảnh #{cfg.post_image_number}...")
                results.append(self.create_post(inst, cfg, stop_check=stop_check))

            if stop_check and stop_check():
                return "Đã dừng Smart Macro"

            if cfg.drop_corn and cfg.target_user.strip():
                if on_step:
                    on_step(f"Smart Macro [5/6]: Tìm '{cfg.target_user}' & thả {cfg.corn_amount} bắp...")
                results.append(self.drop_corn_on_user(inst, cfg, stop_check=stop_check))

            if stop_check and stop_check():
                return "Đã dừng Smart Macro"

            if cfg.logout_and_recreate:
                if on_step:
                    on_step("Smart Macro [6/6]: Đăng xuất → Vào làng → Tạo tài khoản...")
                results.append(self.logout_and_open_register(inst, stop_check=stop_check))
        except MuMuError as exc:
            # Capture screenshot + XML dump ONLY on failure into logs/errors/
            artifacts = self.ui.capture_error_artifacts(inst.serial, f"smart_macro_{inst.name}")
            if artifacts:
                raise MuMuError(f"{exc} (Đã lưu log lỗi: {', '.join(artifacts.values())})") from exc
            raise

        return " | ".join(results) if results else "Smart Macro hoàn tất"

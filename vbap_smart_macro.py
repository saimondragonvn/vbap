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

# Verified 900x1600 overlay dismiss points (animated popups block uiautomator dump)
COMPLETE_PROFILE_SKIP_PT = (450, 1352)  # 'Bỏ qua' text inside 'Hoàn thiện hồ sơ của bạn'
TASK_COMPLETE_CANCEL_PT = (450, 1515)   # Gray cancel/dismiss button on 'Chúc mừng!' modal

POPUP_DISMISS_LABELS = (
    "Cho phép",
    "Trong khi dùng ứng dụng",
    "Chỉ lần này",
    "Bỏ qua",
    "Để sau",
    "Đã hiểu",
    "Đóng",
)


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


def _find_gallery_tiles(xml_text: str) -> list[tuple[int, int]]:
    """Find square photo grid tiles in VBAP's in-app gallery bottom sheet."""
    root = _parse_xml(xml_text)
    if root is None:
        return []
    tiles: list[tuple[int, int]] = []
    for node in root.iter("node"):
        if node.attrib.get("clickable") != "true":
            continue
        rect = _parse_rect(node.attrib.get("bounds", ""))
        if not rect:
            continue
        x1, y1, x2, y2 = rect
        w, h = x2 - x1, y2 - y1
        # Standard 3-column grid tiles are ~295x295 starting below header (y >= 210)
        if y1 >= 200 and 200 <= w <= 360 and 150 <= h <= 360:
            tiles.append(_center(rect))
    tiles.sort(key=lambda pt: (pt[1] // 60, pt[0]))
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


def _find_edit_below_label(xml_text: str, label_prefix: str) -> tuple[tuple[int, int], str] | None:
    """Locate the EditText directly under a TextView label (e.g., 'Doanh nghiệp/Tổ chức *')."""
    root = _parse_xml(xml_text)
    if root is None:
        return None
    prefix = label_prefix.strip().lower()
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

    if label_y is None:
        return None
    candidates = [e for e in edits if 0 < (e[0][1] - label_y) <= 180]
    if not candidates:
        return None
    candidates.sort(key=lambda e: e[0][1] - label_y)
    return candidates[0]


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


def _read_post_corn_count(xml_text: str, corn_y: int) -> int | None:
    """Read total corn counter on the right side of the same action bar row as 'Tặng bắp'."""
    root = _parse_xml(xml_text)
    if root is None:
        return None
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
        if cx >= 550 and abs(cy - corn_y) <= 45:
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

    def _safe_dump(self, serial: str, retries: int = 4, timeout: int = 10) -> str:
        last_err: Exception | None = None
        for attempt in range(retries):
            try:
                return self.mumu.dump_ui_xml(serial, timeout=timeout)
            except Exception as exc:
                last_err = exc
                time.sleep(0.4 + attempt * 0.25)
        raise MuMuError(f"Không đọc được giao diện UI: {last_err}")

    def _dismiss_popups(self, serial: str) -> bool:
        # 1. Instant raw-RGBA detector for animated VBAP overlays (zero uiautomator hang!)
        if self._check_and_tap_overlay(serial):
            return True
        # 2. Fallback XML check for standard system permission / dialog buttons
        try:
            xml = self.mumu.dump_ui_xml(serial, timeout=4)
        except Exception:
            return False
        hit = _find_node_by_labels(xml, POPUP_DISMISS_LABELS, exact=True, min_y=200)
        if hit:
            (x, y), _lbl, _ = hit
            self.mumu.adb_tap(serial, x, y)
            time.sleep(0.5)
            return True
        return False

    def _detect_overlay_popup(self, serial: str) -> str | None:
        """
        Instant (~0.15s) raw RGBA screencap classifier for VBAP's animated overlays
        where `uiautomator dump` always hangs with 'could not get idle state'.
        Returns: 'task_complete' | 'complete_profile' | None
        """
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
            if w != 900 or h != 1600:
                return None
            expected_rgba = w * h * 4
            if len(raw) == 16 + expected_rgba:
                hdr = 16
            elif len(raw) == 12 + expected_rgba:
                hdr = 12
            else:
                return None

            def px(x: int, y: int) -> tuple[int, int, int]:
                i = hdr + (y * w + x) * 4
                return raw[i], raw[i + 1], raw[i + 2]

            tl, tr = px(60, 80), px(840, 80)
            p_orange = px(450, 1386)
            p_gray = px(450, 1515)
            # 'Chúc mừng! Bạn đã hoàn thành nhiệm vụ' dark sunburst modal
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

            # 'Hoàn thiện hồ sơ của bạn' modal on top of NewsfeedScreen
            # Check clean white wings (320, 1352) & (580, 1352) so gray text of 'Bỏ qua' at x=450 NEVER breaks the check!
            p_blue = px(450, 1272)
            p_wleft = px(320, 1352)
            p_wright = px(580, 1352)
            p_wbelow = px(450, 1386)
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
        return None

    def _check_and_tap_overlay(self, serial: str) -> str | None:
        kind = self._detect_overlay_popup(serial)
        if kind == "task_complete":
            self.mumu.adb_tap(serial, TASK_COMPLETE_CANCEL_PT[0], TASK_COMPLETE_CANCEL_PT[1])
            time.sleep(0.65)
            return kind
        if kind == "complete_profile":
            self.mumu.adb_tap(serial, COMPLETE_PROFILE_SKIP_PT[0], COMPLETE_PROFILE_SKIP_PT[1])
            time.sleep(0.65)
            return kind
        return None

    def dismiss_overlay_popups(
        self,
        serial: str,
        max_wait: float = 2.8,
        stop_check: Callable[[], bool] | None = None,
    ) -> list[str]:
        """Poll quickly via raw RGBA screencap to dismiss 'Hoàn thiện hồ sơ' & 'Chúc mừng!' popups."""
        dismissed: list[str] = []
        deadline = time.monotonic() + max_wait
        while time.monotonic() < deadline:
            if stop_check and stop_check():
                break
            kind = self._check_and_tap_overlay(serial)
            if kind:
                dismissed.append(kind)
                # Give app a short moment to reveal another stacked popup if any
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
        wait for NewsfeedScreen -> dismiss 'Hoàn thiện hồ sơ của bạn' via 'Bỏ qua' (450, 1352).
        Skips cleanly if the account is already past this screen.
        """
        serial = inst.serial
        act = _activity_name(self.mumu.get_current_focus(serial))
        parts: list[str] = []

        if act == "UpdateDisplayNameScreen":
            name = (cfg.display_name or "").strip() or "ngochuong"
            input_pt = (450, 677)
            next_pt = (450, 1488)
            try:
                xml = self.mumu.dump_ui_xml(serial, timeout=6)
                node_info = self.mumu._find_node_by_resource_id(xml, "newDisplayName")
                if node_info:
                    input_pt = _center(node_info[0])
                btn_next = _find_node_by_labels(xml, ("Tiếp tục",), exact=True, min_y=1200)
                if btn_next:
                    next_pt = btn_next[0]
            except Exception:
                pass

            self.mumu.adb_tap(serial, input_pt[0], input_pt[1])
            time.sleep(0.25)
            self.mumu.input_unicode_text(inst, name)
            time.sleep(0.35)
            # Hide keyboard cleanly (full Activity, NOT a bottom sheet)
            self.mumu._adb(["shell", "input", "keyevent", "111"], serial=serial)
            time.sleep(0.25)
            self.mumu.adb_tap(serial, next_pt[0], next_pt[1])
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
            time.sleep(0.22)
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
                )
                if found:
                    return found[0], found[1], xml
            except Exception:
                pass
            time.sleep(0.25)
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
                # Back arrow at top-left
                self.mumu.adb_tap(serial, 68, 104)
                time.sleep(0.45)
                continue
            if act == "NewsfeedScreen":
                # Guard: if 'Hoàn thiện hồ sơ' popup arrived late, dismiss it BEFORE tapping Hồ sơ tab!
                if self._check_and_tap_overlay(serial):
                    time.sleep(0.45)
                    continue
                # Bottom bar 6th tab (Hồ sơ) — uiautomator often busy on Newsfeed due to video/animations
                self.mumu.adb_tap(serial, 825, 1538)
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

        # 1. Tap 'Đổi ảnh đại diện'
        btn_avt = self._wait_for_label(serial, ("Đổi ảnh đại diện",), timeout=8.0, stop_check=stop_check)
        if btn_avt:
            self.mumu.adb_tap(serial, btn_avt[0][0], btn_avt[0][1])
        else:
            self.mumu.adb_tap(serial, 220, 574)
        time.sleep(0.35)

        # 2. Tap 'Mở thư viện'
        btn_gal = self._wait_for_label(serial, ("Mở thư viện",), timeout=6.0, stop_check=stop_check)
        if not btn_gal:
            raise MuMuError("Không thấy nút 'Mở thư viện' khi đổi avatar.")
        self.mumu.adb_tap(serial, btn_gal[0][0], btn_gal[0][1])

        # 3. Wait for gallery grid & select a photo tile
        deadline = time.monotonic() + 8.0
        tiles: list[tuple[int, int]] = []
        while time.monotonic() < deadline and not tiles:
            if stop_check and stop_check():
                return "Đã dừng đổi avatar"
            try:
                gal_xml = self.mumu.dump_ui_xml(serial, timeout=6)
                tiles = _find_gallery_tiles(gal_xml)
            except Exception:
                pass
            if not tiles:
                time.sleep(0.25)

        if not tiles:
            # Handle runtime storage permission dialog if first time
            if self._dismiss_popups(serial):
                time.sleep(0.8)
                gal_xml = self._safe_dump(serial)
                tiles = _find_gallery_tiles(gal_xml)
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

        # 5. Wait for crop/preview CameraScreen, then tap blue upload button (↑) at (450, 1495)
        cam_act = self._wait_for_activity(serial, ("CameraScreen",), timeout=8.0, stop_check=stop_check)
        if cam_act != "CameraScreen":
            raise MuMuError(f"Không mở được màn hình cắt ảnh đại diện (đang ở: {cam_act}).")
        time.sleep(0.28)
        self.mumu.adb_tap(serial, 450, 1495)

        # 6. Wait for upload to finish and return to ProfileScreen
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
                hit = self._wait_for_label(serial, ("Thông tin cá nhân",), timeout=6.0, stop_check=stop_check)
                if hit:
                    self.mumu.adb_tap(serial, hit[0][0], hit[0][1])
                else:
                    self.mumu.adb_tap(serial, 450, 690)
                time.sleep(0.8)
                continue
            if act == "ProfileScreen":
                # '...' menu icon at right side of Profile header (below cover photo)
                self.mumu.adb_tap(serial, 832, 560)
                time.sleep(0.8)
                continue
            if act == "NewsfeedScreen":
                self.mumu.adb_tap(serial, 825, 1538)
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
        stop_check: Callable[[], bool] | None = None,
    ) -> str:
        serial = inst.serial
        field = _find_edit_below_label(xml_screen, field_label)
        if not field:
            raise MuMuError(f"Không tìm thấy ô '{field_label}' trên màn hình Chỉnh sửa hồ sơ.")
        (fx, fy), cur_val = field
        if cur_val.strip().lower() == target_value.strip().lower():
            return f"{field_label} đã đúng ({cur_val})"

        # Tap field to open picker modal
        self.mumu.adb_tap(serial, fx, fy)
        title_hit = self._wait_for_label(serial, (modal_title,), timeout=7.0, exact=False, stop_check=stop_check)
        if not title_hit:
            raise MuMuError(f"Không mở được danh sách '{modal_title}'.")
        modal_xml = title_hit[2]

        # Try direct visible match first (prefer row y >= 310 to skip modal title)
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
            # Not visible in top items -> use search input with full Vietnamese Unicode
            search_pt = _find_search_input(modal_xml)
            if search_pt:
                self.mumu.adb_tap(serial, search_pt[0], search_pt[1])
                time.sleep(0.25)
                self.mumu.input_unicode_text(inst, target_value)
                time.sleep(0.8)
                self.mumu.hide_keyboard_if_shown(serial)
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
        time.sleep(0.6)
        return f"{field_label}={target_value}"

    def update_company_and_location(
        self,
        inst: MuMuInstance,
        cfg: SmartMacroConfig,
        stop_check: Callable[[], bool] | None = None,
    ) -> str:
        serial = inst.serial
        if not self._goto_edit_profile(inst, stop_check=stop_check):
            raise MuMuError("Không mở được màn hình 'Chỉnh sửa hồ sơ' (EditProfileScreen).")

        # Scroll down so Doanh nghiệp/Tổ chức * and Địa danh * are both visible
        self.mumu.adb_swipe(serial, 450, 1300, 450, 480, 350)
        time.sleep(0.55)

        notes: list[str] = []
        ep_xml = self._safe_dump(serial)

        if cfg.company.strip():
            # Ensure Doanh nghiệp is visible; scroll a tiny bit if needed
            if not _find_edit_below_label(ep_xml, "Doanh nghiệp"):
                self.mumu.adb_swipe(serial, 450, 1250, 450, 500, 300)
                time.sleep(0.5)
                ep_xml = self._safe_dump(serial)
            notes.append(
                self._select_picker_option(
                    inst,
                    ep_xml,
                    field_label="Doanh nghiệp",
                    target_value=cfg.company.strip(),
                    modal_title="Chọn doanh nghiệp",
                    stop_check=stop_check,
                )
            )
            ep_xml = self._safe_dump(serial)

        if cfg.location.strip():
            if not _find_edit_below_label(ep_xml, "Địa danh"):
                self.mumu.adb_swipe(serial, 450, 1250, 450, 500, 300)
                time.sleep(0.5)
                ep_xml = self._safe_dump(serial)
            notes.append(
                self._select_picker_option(
                    inst,
                    ep_xml,
                    field_label="Địa danh",
                    target_value=cfg.location.strip(),
                    modal_title="Chọn địa danh",
                    stop_check=stop_check,
                )
            )
            ep_xml = self._safe_dump(serial)

        if cfg.save_profile:
            save_btn = _find_node_by_labels(ep_xml, ("Lưu",), exact=True, max_y=180)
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
                self.mumu.adb_tap(serial, 68, 104)
                time.sleep(0.7)
                continue
            if act == "ProfileScreen":
                self.mumu.adb_tap(serial, 68, 1540)  # Trang chủ tab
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

        # 1. Scroll gently to top so 'Đăng gì đó để kiếm thêm bắp nào' sits at (450, 980),
        #    then tap and verify the 'Bài viết mới' bottom sheet actually opened!
        composer_opened = False
        for attempt in range(3):
            if attempt > 0:
                self.mumu.adb_swipe(serial, 450, 420, 450, 1380, 220)
                time.sleep(0.6)
            self.mumu.adb_tap(serial, 450, 980)
            time.sleep(1.1)
            try:
                c_xml = self.mumu.dump_ui_xml(serial, timeout=5)
                if "Bài viết mới" in c_xml or "Nhập nội dung" in c_xml:
                    composer_opened = True
                    break
                # Accidentally opened photo viewer / wrong screen -> press back safely
                if "Bài viết mới" not in c_xml and "Khám phá" not in c_xml:
                    self.mumu.adb_tap(serial, 68, 104)
                    time.sleep(0.6)
            except Exception:
                # If composer opened and cursor blinks immediately, proceed cleanly
                composer_opened = True
                break
        if not composer_opened:
            raise MuMuError("Không mở được khung 'Bài viết mới' trên trang chủ.")

        # 2. Tap gallery photo icon at bottom toolbar [32,1416][98,1472] BEFORE keyboard opens
        self.mumu.adb_tap(serial, 65, 1444)
        time.sleep(0.75)

        # 3. Pick gallery photo #N (1-based -> 0-based tile index)
        target_idx = max(0, int(cfg.post_image_number) - 1)
        # Known 900x1600 fallback coords for 3-column grid (row = idx//3, col = idx%3)
        fb_col = target_idx % 3
        fb_row = target_idx // 3
        pick_pt = (147 + fb_col * 300, 373 + fb_row * 303)
        try:
            gal_xml = self.mumu.dump_ui_xml(serial, timeout=6)
            tiles = _find_gallery_tiles(gal_xml)
            if tiles:
                safe_idx = min(target_idx, len(tiles) - 1)
                pick_pt = tiles[safe_idx]
        except Exception:
            pass

        self.mumu.adb_tap(serial, pick_pt[0], pick_pt[1])
        time.sleep(0.3)

        # 4. Tap 'Thêm' (dynamic with exact known fallback 802, 152)
        add_pt = (802, 152)
        try:
            add_hit = self._wait_for_label(
                serial,
                ("Thêm",),
                timeout=3.0,
                require_clickable=True,
                stop_check=stop_check,
            )
            if add_hit:
                add_pt = add_hit[0]
        except Exception:
            pass
        self.mumu.adb_tap(serial, add_pt[0], add_pt[1])
        time.sleep(0.65)

        # 5. Tap content box ABOVE attached image preview and inject full Vietnamese text
        # (NEVER call hide_keyboard here — ESC/BACK dismisses the composer bottom sheet!)
        self.mumu.adb_tap(serial, 450, 420)
        time.sleep(0.22)
        self.mumu.input_unicode_text(inst, post_text)
        # Give app enough time to validate >=60 chars + hashtag + photo so 'Đăng' enables cleanly
        time.sleep(1.1)

        if stop_check and stop_check():
            return "Đã dừng trước khi bấm Đăng"

        # 6. Tap 'Đăng' top-right (807, 152); retry once if composer stayed open
        self.mumu.adb_tap(serial, 807, 152)
        time.sleep(1.4)
        # If task-complete popup didn't appear and composer still shows 'Bài viết mới', tap Đăng once more
        if not self._detect_overlay_popup(serial):
            try:
                chk_xml = self.mumu.dump_ui_xml(serial, timeout=4)
                if "Bài viết mới" in chk_xml:
                    self.mumu.adb_tap(serial, 807, 152)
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
                self.mumu.adb_tap(serial, 68, 104)
                time.sleep(0.7)
                continue
            if act == "ProfileScreen":
                self.mumu.adb_tap(serial, 68, 1540)  # Trang chủ tab
                time.sleep(0.9)
                continue
            if act == "NewsfeedScreen":
                # Scroll up gently to guarantee top header (Search icon) is visible
                self.mumu.adb_swipe(serial, 450, 420, 450, 1280, 220)
                time.sleep(0.55)
                self.mumu.adb_tap(serial, 763, 112)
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
            # Pull-to-refresh on ProfileScreen to force backend corn sync
            self.mumu.adb_swipe(serial, 450, 620, 450, 1340, 320)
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

        # 1. Focus Search EditText 'Tìm kiếm' and type target user
        search_xml = self._safe_dump(serial)
        s_node = _find_node_by_labels(search_xml, ("Tìm kiếm",), exact=False, max_y=200)
        sx, sy = s_node[0] if s_node else (512, 104)
        self.mumu.adb_tap(serial, sx, sy)
        time.sleep(0.2)
        self.mumu.input_unicode_text(inst, target)
        time.sleep(0.2)
        self.mumu._adb(["shell", "input", "keyevent", "66"], serial=serial)  # Enter / Search
        time.sleep(0.75)

        # 2. Find matching user row in search results (y >= 300)
        res_xml = self._safe_dump(serial)
        user_row = _find_node_by_labels(
            res_xml,
            (target,),
            exact=False,
            require_clickable=True,
            min_y=290,
        ) or _find_node_by_labels(
            res_xml,
            (target,),
            exact=True,
            min_y=290,
        )
        if not user_row:
            raise MuMuError(f"Không tìm thấy người dùng '{target}' trong kết quả tìm kiếm.")
        self.mumu.adb_tap(serial, user_row[0][0], user_row[0][1])

        # 3. Wait for UserProfileScreen
        prof_act = self._wait_for_activity(serial, ("UserProfileScreen",), timeout=8.0, stop_check=stop_check)
        if prof_act != "UserProfileScreen":
            raise MuMuError(f"Không mở được trang cá nhân của '{target}' (đang ở: {prof_act}).")
        time.sleep(0.45)

        # 4. Scroll down until 'Tặng bắp' button of the newest post appears in safe middle zone (250..1450)
        corn_pt: tuple[int, int] | None = None
        before_count: int | None = None
        for _ in range(7):
            if stop_check and stop_check():
                return "Đã dừng trước khi thả bắp"
            self.mumu.adb_swipe(serial, 450, 1280, 450, 460, 280)
            time.sleep(0.42)
            try:
                p_xml = self.mumu.dump_ui_xml(serial, timeout=6)
                hit = _find_node_by_labels(
                    p_xml,
                    ("Tặng bắp",),
                    exact=True,
                    require_clickable=True,
                    min_y=220,
                    max_y=1460,
                )
                if hit:
                    corn_pt = hit[0]
                    before_count = _read_post_corn_count(p_xml, corn_pt[1])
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
                saw_error = any(w in low_after for w in insufficient_words)
                after_count = _read_post_corn_count(after_xml, corn_pt[1])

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
                self.mumu.adb_tap(serial, 832, 560)  # '...' menu button
                time.sleep(0.5)
                continue
            if act == "NewsfeedScreen":
                self.mumu.adb_tap(serial, 825, 1538)  # Hồ sơ tab
                time.sleep(0.55)
                continue
            # Back out of UserProfileScreen, SearchScreen, EditProfileScreen, etc.
            self.mumu.adb_tap(serial, 68, 104)
            time.sleep(0.45)

        act = _activity_name(self.mumu.get_current_focus(serial))
        if act == "ProfileSettingScreen":
            # 2. Scroll to bottom and tap 'Đăng xuất'
            logout_hit = None
            for _ in range(3):
                self.mumu.adb_swipe(serial, 450, 1380, 450, 220, 240)
                time.sleep(0.35)
                try:
                    s_xml = self.mumu.dump_ui_xml(serial, timeout=6)
                    logout_hit = _find_node_by_labels(
                        s_xml,
                        ("Đăng xuất",),
                        exact=True,
                        require_clickable=True,
                        min_y=400,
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
                min_y=900,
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

        # 4. On OnboardingScreen -> tap 'Vào làng'
        if act == "OnboardingScreen":
            village_hit = self._wait_for_label(
                serial,
                ("Vào làng",),
                timeout=6.0,
                require_clickable=True,
                stop_check=stop_check,
            )
            if village_hit:
                self.mumu.adb_tap(serial, village_hit[0][0], village_hit[0][1])
            else:
                self.mumu.adb_tap(serial, 450, 1484)
            act = self._wait_for_activity(
                serial,
                ("LoginScreen", "RegisterScreen"),
                timeout=8.0,
                stop_check=stop_check,
            )

        # 5. On LoginScreen -> tap 'Đăng ký' (or 'Tạo tài khoản')
        if act == "LoginScreen":
            reg_hit = self._wait_for_label(
                serial,
                ("Đăng ký", "Tạo tài khoản"),
                timeout=6.0,
                require_clickable=True,
                min_y=900,
                stop_check=stop_check,
            )
            if reg_hit:
                self.mumu.adb_tap(serial, reg_hit[0][0], reg_hit[0][1])
            else:
                self.mumu.adb_tap(serial, 572, 1148)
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

        return " | ".join(results) if results else "Smart Macro hoàn tất"

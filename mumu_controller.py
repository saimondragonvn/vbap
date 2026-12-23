"""MuMuPlayer 12 discovery, window focus, and ADB UI input automation."""

from __future__ import annotations

import ctypes
import json
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path


class MuMuError(RuntimeError):
    """Raised when MuMuPlayer or ADB operations fail."""


@dataclass(frozen=True)
class MuMuInstance:
    index: str
    name: str
    adb_host: str
    adb_port: int
    is_started: bool
    main_wnd: str = ""
    pid: int = 0

    @property
    def serial(self) -> str:
        return f"{self.adb_host}:{self.adb_port}"

    @property
    def label(self) -> str:
        state = "Đang chạy" if self.is_started else "Đã tắt"
        port_info = self.serial if self.adb_port else "chưa có ADB"
        return f"{self.name} (idx {self.index} | {port_info} | {state})"


PHONE_KEYWORDS = (
    "điện thoại",
    "dien thoai",
    "số điện thoại",
    "so dien thoai",
    "sdt",
    "sđt",
    "phone",
    "mobile",
    "09",
    "nhập số",
    "nhap so",
)

OTP_KEYWORDS = (
    "otp",
    "mã xác",
    "ma xac",
    "xác thực",
    "xac thuc",
    "code",
    "verify",
    "nhập mã",
    "nhap ma",
)


def _run_hidden(cmd: list[str], timeout: int = 15) -> subprocess.CompletedProcess[str]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=creationflags,
    )


def format_phone_for_input(phone: str, strip_leading_zero: bool = False) -> str:
    """Normalize phone digits and optionally strip leading 0 (for +84 prefix fields)."""
    digits = re.sub(r"\D+", "", phone)
    if digits.startswith("84") and len(digits) >= 11:
        digits = "0" + digits[2:]
    if strip_leading_zero and digits.startswith("0"):
        return digits[1:]
    return digits


def copy_to_windows_clipboard(text: str) -> None:
    """Copy text to Windows clipboard using clip.exe."""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run(
        ["clip"],
        input=text,
        text=True,
        encoding="utf-8",
        creationflags=creationflags,
        check=False,
    )


def focus_mumu_window(main_wnd_hex: str) -> bool:
    """Bring the running MuMuPlayer window to the foreground on Windows."""
    if not main_wnd_hex:
        return False
    try:
        hwnd = int(main_wnd_hex, 16)
        user32 = ctypes.windll.user32
        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


class MuMuController:
    """Controls MuMuPlayer 12 instances through MuMuManager.exe and adb.exe."""

    def __init__(self, adb_path: str, mumu_manager_path: str):
        self.adb_path = adb_path
        self.mumu_manager_path = mumu_manager_path

    def list_instances(self, only_running: bool = False) -> list[MuMuInstance]:
        if not Path(self.mumu_manager_path).exists():
            raise MuMuError(f"Không tìm thấy MuMuManager.exe tại: {self.mumu_manager_path}")

        res = _run_hidden([self.mumu_manager_path, "info", "-v", "all"], timeout=15)
        if res.returncode != 0:
            raise MuMuError(f"MuMuManager lỗi: {res.stderr.strip() or res.stdout.strip()}")

        try:
            raw_json = json.loads(res.stdout)
        except json.JSONDecodeError as exc:
            raise MuMuError("Không đọc được JSON từ MuMuManager info -v all") from exc

        instances: list[MuMuInstance] = []
        # Single instance returns dict with "index", multi returns {"0": {...}, "3": {...}}
        items = [raw_json] if "index" in raw_json else list(raw_json.values())
        for item in items:
            if not isinstance(item, dict):
                continue
            is_started = bool(item.get("is_android_started"))
            if only_running and not is_started:
                continue
            instances.append(
                MuMuInstance(
                    index=str(item.get("index", "")),
                    name=str(item.get("name", f"MuMu-{item.get('index', '')}")),
                    adb_host=str(item.get("adb_host_ip", "127.0.0.1")),
                    adb_port=int(item.get("adb_port") or 0),
                    is_started=is_started,
                    main_wnd=str(item.get("main_wnd", "")),
                    pid=int(item.get("pid") or 0),
                )
            )
        return sorted(instances, key=lambda x: (not x.is_started, int(x.index) if x.index.isdigit() else 999))

    def _adb(self, args: list[str], serial: str | None = None, timeout: int = 15) -> str:
        if not Path(self.adb_path).exists():
            raise MuMuError(f"Không tìm thấy adb.exe tại: {self.adb_path}")
        cmd = [self.adb_path]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(args)
        res = _run_hidden(cmd, timeout=timeout)
        if res.returncode != 0:
            raise MuMuError(f"ADB lỗi ({' '.join(args)}): {res.stderr.strip() or res.stdout.strip()}")
        return res.stdout

    def connect(self, instance: MuMuInstance) -> str:
        if not instance.is_started or not instance.adb_port:
            raise MuMuError(f"Máy ảo '{instance.name}' chưa khởi động hoặc chưa có cổng ADB.")
        out = self._adb(["connect", instance.serial])
        if "cannot connect" in out.lower() or "refused" in out.lower():
            raise MuMuError(f"Không kết nối được ADB tới {instance.serial}: {out.strip()}")
        return out.strip()

    def get_current_focus(self, serial: str) -> str:
        out = self._adb(["shell", "dumpsys", "window"], serial=serial)
        for line in out.splitlines():
            if "mCurrentFocus" in line:
                return line.strip()
        return ""

    def dump_ui_xml(self, serial: str) -> str:
        self._adb(["shell", "uiautomator", "dump", "/sdcard/vbap_ui_dump.xml"], serial=serial, timeout=20)
        return self._adb(["shell", "cat", "/sdcard/vbap_ui_dump.xml"], serial=serial, timeout=15)

    @staticmethod
    def _parse_bounds(bounds: str) -> tuple[int, int] | None:
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds or "")
        if not m:
            return None
        x1, y1, x2, y2 = map(int, m.groups())
        if x2 <= x1 or y2 <= y1:
            return None
        return (x1 + x2) // 2, (y1 + y2) // 2

    def find_input_field(self, xml_text: str, field_type: str = "phone") -> tuple[int, int, str] | None:
        """
        Find best EditText center (x, y, matched_label) on current screen.
        Branch 1: Match EditText text/content-desc/resource-id against keywords.
        Branch 2: Match a TextView label directly above an EditText.
        Branch 3: Fall back to a currently focused EditText.
        """
        xml_start = xml_text.find("<?xml")
        if xml_start != -1:
            xml_text = xml_text[xml_start:]
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return None

        # Branch 0: Exact known VBAP resource-id match
        if field_type == "phone":
            for node in root.iter("node"):
                rid = (node.attrib.get("resource-id") or "").strip().lower()
                if rid == "register-phone" and node.attrib.get("enabled", "true") == "true":
                    center = self._parse_bounds(node.attrib.get("bounds", ""))
                    if center:
                        return center[0], center[1], "register-phone"

        keywords = PHONE_KEYWORDS if field_type == "phone" else OTP_KEYWORDS
        edit_nodes: list[ET.Element] = []
        label_nodes: list[tuple[str, tuple[int, int]]] = []

        for node in root.iter("node"):
            cls = node.attrib.get("class", "")
            enabled = node.attrib.get("enabled", "true") == "true"
            text = (node.attrib.get("text") or "").strip()
            desc = (node.attrib.get("content-desc") or "").strip()
            rid = (node.attrib.get("resource-id") or "").strip()

            if "EditText" in cls and enabled:
                edit_nodes.append(node)
                haystack = f"{text} {desc} {rid}".lower()
                if any(kw in haystack for kw in keywords):
                    center = self._parse_bounds(node.attrib.get("bounds", ""))
                    if center:
                        return center[0], center[1], text or desc or rid or "EditText"
            elif "TextView" in cls and text:
                center = self._parse_bounds(node.attrib.get("bounds", ""))
                if center and any(kw in text.lower() for kw in keywords):
                    label_nodes.append((text, center))

        # Branch 2: Nearest EditText below a matching TextView label
        for label_text, (_, ly) in label_nodes:
            best_node: tuple[int, int, int] | None = None
            for node in edit_nodes:
                center = self._parse_bounds(node.attrib.get("bounds", ""))
                if center and 0 < (center[1] - ly) < 220:
                    dist = center[1] - ly
                    if best_node is None or dist < best_node[2]:
                        best_node = (center[0], center[1], dist)
            if best_node:
                return best_node[0], best_node[1], f"Ô dưới '{label_text}'"

        # Branch 3: Currently focused EditText
        for node in edit_nodes:
            if node.attrib.get("focused") == "true":
                center = self._parse_bounds(node.attrib.get("bounds", ""))
                if center:
                    return center[0], center[1], "Ô EditText đang focus"

        return None

    def clear_focused_input(self, serial: str) -> None:
        """Select all and delete existing text in the focused Android input."""
        # KEYCODE_MOVE_END (123) + select all via Ctrl+A or multiple DEL
        self._adb(["shell", "input", "keyevent", "123"], serial=serial)
        self._adb(
            ["shell", "input", "keyevent", "--longpress"] + ["67"] * 12,
            serial=serial,
        )

    def paste_text(
        self,
        instance: MuMuInstance,
        text: str,
        mode: str = "auto",  # "auto" | "direct"
        field_type: str = "phone",  # "phone" | "otp"
        clear_first: bool = True,
        bring_to_front: bool = True,
    ) -> str:
        """
        Switch to MuMu, connect ADB, locate/focus input, and type the text.
        Returns a human-readable description of which branch was used.
        """
        self.connect(instance)
        if bring_to_front and instance.main_wnd:
            focus_mumu_window(instance.main_wnd)
            time.sleep(0.2)

        copy_to_windows_clipboard(text)

        branch_note = "Dán trực tiếp vào ô đang chọn (Direct)"
        if mode == "auto":
            try:
                xml_text = self.dump_ui_xml(instance.serial)
                found = self.find_input_field(xml_text, field_type=field_type)
                if found:
                    x, y, label = found
                    self._adb(["shell", "input", "tap", str(x), str(y)], serial=instance.serial)
                    time.sleep(0.25)
                    branch_note = f"Tự động tìm thấy & bấm [{label}] tại ({x}, {y})"
                else:
                    branch_note = "Không thấy ô khớp tên → Fallback dán thẳng vào ô đang focus"
            except MuMuError:
                branch_note = "Không dump được UI → Fallback dán thẳng vào ô đang focus"

        if clear_first:
            self.clear_focused_input(instance.serial)
            time.sleep(0.1)

        # ADB input text (digits/alphanumeric safe)
        safe_text = text.replace(" ", "%s")
        self._adb(["shell", "input", "text", safe_text], serial=instance.serial)
        return branch_note

    def is_keyboard_shown(self, serial: str) -> bool:
        try:
            out = self._adb(["shell", "dumpsys", "input_method"], serial=serial, timeout=10)
            return "mInputShown=true" in out
        except MuMuError:
            return False

    def hide_keyboard_if_shown(self, serial: str) -> bool:
        if self.is_keyboard_shown(serial):
            self._adb(["shell", "input", "keyevent", "111"], serial=serial)  # ESC / hide IME
            time.sleep(0.25)
            if self.is_keyboard_shown(serial):
                self._adb(["shell", "input", "keyevent", "4"], serial=serial)  # BACK
                time.sleep(0.25)
            return True
        return False

    def find_button_by_text(
        self,
        xml_text: str,
        button_texts: tuple[str, ...],
        prefer_bottom: bool = True,
        min_y: int = 0,
    ) -> tuple[int, int, str] | None:
        """Find a button/TextView matching any text in button_texts."""
        xml_start = xml_text.find("<?xml")
        if xml_start != -1:
            xml_text = xml_text[xml_start:]
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return None

        targets = tuple(t.strip().lower() for t in button_texts)
        candidates: list[tuple[int, int, str]] = []
        for node in root.iter("node"):
            text = (node.attrib.get("text") or "").strip()
            desc = (node.attrib.get("content-desc") or "").strip()
            enabled = node.attrib.get("enabled", "true") == "true"
            if not enabled:
                continue
            low_text = text.lower()
            low_desc = desc.lower()
            if low_text in targets or low_desc in targets:
                center = self._parse_bounds(node.attrib.get("bounds", ""))
                if center and center[1] >= min_y:
                    candidates.append((center[0], center[1], text or desc))

        if not candidates:
            return None
        candidates.sort(key=lambda c: c[1], reverse=prefer_bottom)
        return candidates[0]

    def tap_button(
        self,
        instance: MuMuInstance,
        button_texts: tuple[str, ...] = ("Đăng ký",),
        hide_keyboard: bool = True,
        min_y: int = 700,
    ) -> str | None:
        """Locate and tap a button on screen (e.g. bottom 'Đăng ký' button)."""
        self.connect(instance)
        if hide_keyboard:
            self.hide_keyboard_if_shown(instance.serial)
        xml_text = self.dump_ui_xml(instance.serial)
        found = self.find_button_by_text(xml_text, button_texts, prefer_bottom=True, min_y=min_y)
        if not found:
            return None
        x, y, label = found
        self._adb(["shell", "input", "tap", str(x), str(y)], serial=instance.serial)
        return f"Đã bấm nút [{label}] tại ({x}, {y})"

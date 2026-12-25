"""Window-independent Android UI Driver backed by uiautomator2 + ADB and `config/selectors.json`.

Extends `core.ui_actions.UIActions` with canonical screen detection, popup dismissal,
UI-first Back navigation, app relaunch, and per-device/per-step Tier-4 error artifact capture.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.ui_actions import (
    DEFAULT_ERROR_LOG_DIR,
    DEFAULT_SELECTORS_PATH,
    ActionResult,
    SelectorStore,
    UIActions,
    _safe_tag,
)

if TYPE_CHECKING:
    from mumu_controller import MuMuController, MuMuInstance

ACTIVITY_TO_SCREEN_ID: dict[str, str] = {
    "RegisterScreen": "REGISTER",
    "VerifyOtpScreen": "OTP_VERIFY",
    "VerifyOtp": "OTP_VERIFY",
    "UpdateDisplayNameScreen": "UPDATE_DISPLAY_NAME",
    "NewsfeedScreen": "NEWSFEED",
    "ProfileScreen": "PROFILE",
    "ProfileSettingScreen": "PROFILE_SETTINGS",
    "EditProfileScreen": "EDIT_PROFILE",
    "CameraScreen": "CAMERA_CROP",
    "SearchScreen": "SEARCH",
    "UserProfileScreen": "USER_PROFILE",
    "PostDetailScreen": "POST_DETAIL",
    "OnboardingScreen": "ONBOARDING",
    "LoginScreen": "LOGIN",
}


class UIDriver(UIActions):
    """High-level ADB/u2 UI driver with screen classification and recovery primitives."""

    def __init__(
        self,
        mumu: MuMuController,
        selectors_path: str | Path = DEFAULT_SELECTORS_PATH,
        error_log_dir: str | Path = DEFAULT_ERROR_LOG_DIR,
    ):
        super().__init__(mumu, selectors_path=selectors_path, error_log_dir=error_log_dir)

    def _extract_activity(self, focus_line: str) -> str:
        if not focus_line or "/" not in focus_line:
            return ""
        part = focus_line.split("/")[-1].strip().rstrip("}")
        return part.split()[-1].split(".")[-1]

    def detect_current_screen(self, serial: str, *, xml_text: str | None = None, read_xml: bool = True) -> str:
        """
        Classify the active VBAP screen into a canonical state ID using u2 focus + lightweight XML.
        Checks ANR dialogs & overlays/sheets BEFORE base Activity names so freezes/popups are never masked.
        """
        focus = self.mumu.get_current_focus(serial)
        low_focus = (focus or "").lower()
        if any(h in low_focus for h in ("application not responding", "not responding", "không phản hồi")):
            return "APP_NOT_RESPONDING"

        act = self._extract_activity(focus)
        raw_xml = xml_text
        if raw_xml is None and read_xml:
            try:
                raw_xml = self.mumu.dump_ui_xml(serial, timeout=4, retries=1, compressed=True)
            except Exception:
                raw_xml = ""

        low_xml = (raw_xml or "").lower()
        if low_xml:
            anr_hints = self.selectors._data.get("anr_dialog_hints") or (
                "application not responding",
                "isn't responding",
                "not responding",
                "không phản hồi",
                "aerr_wait",
                "aerr_close",
            )
            if any(str(h).lower() in low_xml for h in anr_hints):
                return "APP_NOT_RESPONDING"
            if "bạn đã hoàn thành nhiệm vụ" in low_xml:
                return "POPUP_TASK_COMPLETE"
            if "hoàn thiện hồ sơ" in low_xml:
                return "POPUP_COMPLETE_PROFILE"
            if "chắc chắn muốn đăng xuất" in low_xml:
                return "POPUP_LOGOUT_CONFIRM"
            if "chọn thư mục khác" in low_xml and "gần đây" in low_xml:
                return "GALLERY_SHEET"
            if "design_bottom_sheet" in low_xml and ("bài viết mới" in low_xml or "nhập nội dung" in low_xml):
                return "COMPOSER_NEW_POST"
            if "otp-input-container" in low_xml or "nhập mã xác minh" in low_xml:
                return "OTP_VERIFY"
            if "register-phone" in low_xml or "register-fullname" in low_xml:
                return "REGISTER"
            if "newdisplayname" in low_xml:
                return "UPDATE_DISPLAY_NAME"

        return ACTIVITY_TO_SCREEN_ID.get(act, "UNKNOWN")

    def handle_anr_if_present(self, instance: MuMuInstance, *, force_close: bool = False) -> str | None:
        """Detect and recover from Android 'App isn't responding' (ANR) dialog via Wait -> Force-Stop+Relaunch."""
        serial = instance.serial
        if not self.mumu.detect_anr_dialog(serial):
            return None
        return self.mumu.recover_from_anr(instance, force_close=force_close)

    def dismiss_blocking_popups(self, serial: str, *, max_attempts: int = 2) -> list[str]:
        """Attempt to close blocking overlays or system permission dialogs via real XML selectors."""
        labels = self.selectors.popup_labels()
        specs = [{"description": lbl, "clickable": True, "enabled": True} for lbl in labels] + [
            {"text": lbl} for lbl in labels
        ]
        dismissed: list[str] = []
        for _ in range(max(1, int(max_attempts))):
            hit = self.find_element(serial, specs, timeout=0.0)
            if hit is None:
                break
            self.mumu.adb_tap(serial, hit[1][0], hit[1][1])
            dismissed.append(hit[2])
            time.sleep(0.28)
        return dismissed

    def press_back_ui(self, serial: str) -> bool:
        """Tap the top-left Back button node inside UI hierarchy, falling back to Android KEYCODE_BACK."""
        try:
            w, h = self.screen_size(serial)
            xml_text = self.mumu.dump_ui_xml(serial, timeout=4, retries=1, compressed=False)
            idx = xml_text.find("<?xml")
            if idx != -1:
                xml_text = xml_text[idx:]
            root = ET.fromstring(xml_text)
            candidates: list[tuple[int, int]] = []
            for node in root.iter("node"):
                if node.attrib.get("clickable") != "true":
                    continue
                if node.attrib.get("enabled", "true") != "true":
                    continue
                m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.attrib.get("bounds", ""))
                if not m:
                    continue
                x1, y1, x2, y2 = map(int, m.groups())
                if x2 <= x1 or y2 <= y1:
                    continue
                cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
                if cx <= int(round(w * 0.22)) and cy <= int(round(h * 0.14)):
                    candidates.append((cx, cy))
            if candidates:
                candidates.sort(key=lambda pt: pt[0])
                self.mumu.adb_tap(serial, candidates[0][0], candidates[0][1])
                return True
        except Exception:
            pass
        try:
            self.mumu._adb(["shell", "input", "keyevent", "4"], serial=serial, timeout=6)
            return True
        except Exception:
            return False

    def relaunch_app(self, instance: MuMuInstance, timeout: float = 8.0) -> ActionResult:
        """Bring VBAP back cleanly via its public LAUNCHER Activity (`am start`)."""
        return self.open_screen(instance, "launcher", timeout=timeout)

    def save_step_error_artifacts(
        self,
        serial: str,
        device_id: str,
        step_name: str,
        error_message: str = "",
        *,
        error_log_dir: str | Path | None = None,
    ) -> dict[str, str]:
        """
        Save screenshot PNG, `dump_hierarchy()` XML, and metadata JSON into
        `logs/errors/<device_id>_<step_name>/` ONLY when Tier 4 circuit breaker fires.
        """
        root_dir = Path(error_log_dir) if error_log_dir is not None else self.error_log_dir
        folder = root_dir / f"{_safe_tag(device_id)}_{_safe_tag(step_name)}"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:-3]
        saved: dict[str, str] = {"dir": str(folder)}

        # 1. Dump UI hierarchy XML
        xml_path = folder / f"{stamp}_ui.xml"
        try:
            dev = self.mumu.get_u2_device(serial)
            xml_text = ""
            if dev is not None:
                with self.mumu._get_serial_lock(serial):
                    xml_text = dev.dump_hierarchy(compressed=False)
            if not xml_text:
                xml_text = self.mumu.dump_ui_xml(serial, timeout=6, retries=1, compressed=False)
            if xml_text:
                xml_path.write_text(xml_text, encoding="utf-8")
                saved["xml"] = str(xml_path)
        except Exception:
            pass

        # 2. Single-shot PNG screenshot (freed immediately)
        png_path = folder / f"{stamp}_screen.png"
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

        if not wrote_png:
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

        # 3. Structured error metadata
        meta_path = folder / f"{stamp}_error.json"
        meta = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "device_id": device_id,
            "serial": serial,
            "step": step_name,
            "error": str(error_message),
            "artifacts": dict(saved),
        }
        try:
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            saved["meta"] = str(meta_path)
        except Exception:
            pass
        return saved


__all__ = ["ACTIVITY_TO_SCREEN_ID", "ActionResult", "SelectorStore", "UIActions", "UIDriver"]

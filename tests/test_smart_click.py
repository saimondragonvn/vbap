"""Unit tests for 3-tier smart_click(): parent-walk (Type B), Tier 1->2->3 escalation, keyboard hide, single_shot OTP lock, and red-box debug artifacts."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from core.ui_actions import UIActions
from mumu_controller import MuMuInstance

PARENT_CHILD_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<hierarchy rotation="0">'
    '<node class="android.view.ViewGroup" clickable="false" enabled="true" bounds="[0,0][900,1600]">'
    '<node class="android.view.ViewGroup" content-desc="Đăng ký" clickable="true" enabled="true" bounds="[60,1180][840,1276]">'
    '<node class="android.widget.TextView" text="Đăng ký" clickable="false" enabled="true" bounds="[380,1208][520,1248]" />'
    "</node>"
    "</node>"
    "</hierarchy>"
)


class _FakeU2Element:
    def __init__(self, info: dict, on_click):
        self._info = info
        self._on_click = on_click
        self.exists = True
        self.count = 1

    @property
    def info(self) -> dict:
        return self._info

    def click(self) -> None:
        self._on_click()


class _FakeU2Device:
    def __init__(self, resolver):
        self._resolver = resolver

    def __call__(self, **kwargs):
        return self._resolver(kwargs)

    def screenshot(self):
        return Image.new("RGB", (900, 1600), color=(20, 30, 50))


class _FakeMuMuForSmartClick:
    def __init__(self, *, xml_fn, u2_resolver=None, ime_shown: bool = False):
        self._xml_fn = xml_fn
        self._u2_dev = _FakeU2Device(u2_resolver) if u2_resolver is not None else None
        self._lock = threading.Lock()
        self.ime_shown = ime_shown
        self.hide_ime_calls = 0
        self.taps: list[tuple[int, int]] = []
        self.swipes: list[tuple[int, int, int, int, int]] = []
        self.adb_path = "adb.exe"

    def connect(self, _inst) -> None:
        pass

    def get_screen_size(self, _serial: str) -> tuple[int, int]:
        return (900, 1600)

    def _get_serial_lock(self, _serial: str) -> threading.Lock:
        return self._lock

    def get_u2_device(self, _serial: str):
        return self._u2_dev

    def _drop_u2_device(self, _serial: str) -> None:
        pass

    def dump_ui_xml(self, _serial: str, **_kwargs) -> str:
        return self._xml_fn()

    def is_keyboard_shown(self, _serial: str) -> bool:
        return self.ime_shown

    def hide_keyboard_if_shown(self, _serial: str) -> bool:
        if self.ime_shown:
            self.hide_ime_calls += 1
            self.ime_shown = False
            return True
        return False

    def adb_tap(self, _serial: str, x: int, y: int) -> None:
        self.taps.append((x, y))

    def adb_swipe(self, _serial: str, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 250) -> None:
        self.swipes.append((x1, y1, x2, y2, duration_ms))


class _MissingObj:
    exists = False
    count = 0


class TestSmartClick3TierAndSingleShot(unittest.TestCase):
    def setUp(self) -> None:
        self.inst = MuMuInstance(index=0, name="vbap1", adb_host="127.0.0.1", adb_port=16481, is_started=True)

    def test_01_parent_walk_resolves_clickable_parent_from_textview_and_hides_keyboard(self) -> None:
        """Type (B) TextView clickable='false' walks up to parent ViewGroup [60,1180][840,1276] and hides IME."""
        u2_clicks = []

        def _resolve(kw):
            if kw.get("description") == "Đăng ký" and kw.get("clickable") is True:
                return _FakeU2Element(
                    {"bounds": {"left": 60, "top": 1180, "right": 840, "bottom": 1276}, "clickable": True, "enabled": True, "contentDescription": "Đăng ký"},
                    lambda: u2_clicks.append("parent"),
                )
            if kw.get("text") == "Đăng ký":
                return _FakeU2Element(
                    {"bounds": {"left": 380, "top": 1208, "right": 520, "bottom": 1248}, "clickable": False, "enabled": True, "text": "Đăng ký"},
                    lambda: u2_clicks.append("leaf_should_not_be_used"),
                )
            return _MissingObj()

        fake = _FakeMuMuForSmartClick(xml_fn=lambda: PARENT_CHILD_XML, u2_resolver=_resolve, ime_shown=True)
        ui = UIActions(fake)
        logs: list[str] = []

        with patch("core.ui_actions.time.sleep", return_value=None):
            res = ui.smart_click(
                self.inst,
                {"text": "Đăng ký"},
                timeout=1.0,
                settle_delay=0.0,
                on_log=logs.append,
            )

        self.assertTrue(res.ok)
        self.assertEqual(res.tier_used, 1)
        self.assertEqual(res.bounds, (60, 1180, 840, 1276))
        self.assertEqual(res.point, (450, 1228))
        self.assertEqual(fake.hide_ime_calls, 1)
        self.assertEqual(u2_clicks, ["parent"])
        self.assertTrue(any("Tầng 1" in ln for ln in logs))

    def test_02_escalates_tier1_to_tier2_to_tier3_when_post_verify_fails(self) -> None:
        """When Tier 1 u2.click and Tier 2 ADB tap do not dismiss element, escalates cleanly to Tier 3 swipe 80ms."""
        state = {"gone": False, "t1_calls": 0}

        def _resolve(kw):
            if state["gone"]:
                return _MissingObj()
            if kw.get("description") == "Đăng":
                return _FakeU2Element(
                    {"bounds": {"left": 746, "top": 104, "right": 868, "bottom": 200}, "clickable": True, "enabled": True, "contentDescription": "Đăng"},
                    lambda: state.__setitem__("t1_calls", state["t1_calls"] + 1),
                )
            return _MissingObj()

        fake = _FakeMuMuForSmartClick(xml_fn=lambda: "", u2_resolver=_resolve)
        orig_swipe = fake.adb_swipe

        def _swipe_succeeds(serial, x1, y1, x2, y2, dur=250):
            orig_swipe(serial, x1, y1, x2, y2, dur)
            state["gone"] = True

        fake.adb_swipe = _swipe_succeeds
        ui = UIActions(fake)

        with patch("core.ui_actions.time.sleep", return_value=None):
            res = ui.smart_click(
                self.inst,
                "post.publish",
                timeout=1.0,
                settle_delay=0.0,
                expect_gone=True,
                verify_timeout=0.25,
            )

        self.assertTrue(res.ok)
        self.assertEqual(res.tier_used, 3)
        self.assertEqual(res.method, "tier3_adb_swipe")
        self.assertEqual(state["t1_calls"], 1)
        self.assertEqual(len(fake.taps), 1)
        self.assertEqual(len(fake.swipes), 1)
        # Verify y_ratio_in_bounds=0.65 from selectors.json cleared y<=144 overlay!
        self.assertEqual(fake.swipes[0], (807, 166, 807, 166, 80))

    def test_03_single_shot_locks_otp_submit_and_blocks_duplicate_calls(self) -> None:
        """single_shot=True fires exactly once and hard-locks subsequent calls for the same rented order."""
        state = {"on_otp": False, "clicks": 0}

        def _resolve(kw):
            if kw.get("resourceId") == "otp-input-container":
                if state["on_otp"]:
                    return _FakeU2Element({"bounds": {"left": 185, "top": 345, "right": 715, "bottom": 453}}, lambda: None)
                return _MissingObj()
            if kw.get("resourceId") == "register-submit":
                if state["on_otp"]:
                    return _MissingObj()
                return _FakeU2Element(
                    {"bounds": {"left": 60, "top": 1180, "right": 840, "bottom": 1276}, "clickable": True, "enabled": True},
                    lambda: (state.__setitem__("clicks", state["clicks"] + 1), state.__setitem__("on_otp", True)),
                )
            return _MissingObj()

        fake = _FakeMuMuForSmartClick(xml_fn=lambda: PARENT_CHILD_XML, u2_resolver=_resolve)
        ui = UIActions(fake)
        lock_key = "127.0.0.1:16481:ord-999:register.submit"

        with patch("core.ui_actions.time.sleep", return_value=None):
            r1 = ui.smart_click(
                self.inst,
                "register.submit",
                timeout=1.0,
                settle_delay=0.0,
                expect_appear="otp.input",
                single_shot=True,
                single_shot_key=lock_key,
            )
            r2 = ui.smart_click(
                self.inst,
                "register.submit",
                timeout=1.0,
                settle_delay=0.0,
                expect_appear="otp.input",
                single_shot=True,
                single_shot_key=lock_key,
            )

        self.assertTrue(r1.ok)
        self.assertEqual(r1.tier_used, 1)
        self.assertTrue(r2.ok)
        self.assertEqual(r2.method, "single_shot_locked")
        self.assertEqual(r2.tier_used, 0)
        self.assertEqual(state["clicks"], 1)

    def test_04_total_failure_saves_red_boxed_png_and_xml_in_debug_clicks(self) -> None:
        """When all 3 tiers fail verification, captures red-annotated PNG + XML into debug_clicks dir."""
        def _resolve(kw):
            if kw.get("description") == "Đăng":
                return _FakeU2Element(
                    {"bounds": {"left": 746, "top": 104, "right": 868, "bottom": 200}, "clickable": True, "enabled": True},
                    lambda: None,
                )
            return _MissingObj()

        fake = _FakeMuMuForSmartClick(xml_fn=lambda: PARENT_CHILD_XML, u2_resolver=_resolve)
        with tempfile.TemporaryDirectory() as tmp:
            ui = UIActions(fake, debug_click_dir=Path(tmp) / "debug_clicks")
            with patch("core.ui_actions.time.sleep", return_value=None):
                res = ui.smart_click(
                    self.inst,
                    "post.publish",
                    timeout=0.5,
                    settle_delay=0.0,
                    expect_gone=True,
                    verify_timeout=0.2,
                )

            self.assertFalse(res.ok)
            self.assertIsNotNone(res.error_artifacts)
            assert res.error_artifacts is not None
            png_path = Path(res.error_artifacts["png"])
            xml_path = Path(res.error_artifacts["xml"])
            self.assertTrue(png_path.exists())
            self.assertTrue(xml_path.exists())
            # Verify red marker pixels (239, 68, 68) were drawn around (807, 166)
            with Image.open(png_path) as img:
                self.assertEqual(img.getpixel((746, 104)), (239, 68, 68))


if __name__ == "__main__":
    unittest.main()

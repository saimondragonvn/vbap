"""Unit tests for Phase 4 create_post: verified paste, safe lower-bounds 'Đăng' tap, retry on swallowed tap, and upload wait."""

from __future__ import annotations

import threading
import unittest
from unittest.mock import patch

from mumu_controller import MuMuError, MuMuInstance
from ui_driver import UIDriver
from vbap_smart_macro import SmartMacroConfig, VBAPSmartMacro, _inspect_composer_xml

POEM = "Nắng sớm lay nhẹ rèm mây,\nGió đưa hương lúa tràn đầy lối xa.\n#vbap"


def _make_composer_xml(*, text: str = POEM, has_image: bool = True, publish_enabled: bool = True) -> str:
    img_block = (
        '<node class="android.widget.HorizontalScrollView" bounds="[0,861][900,1358]">'
        '<node class="android.widget.ImageView" bounds="[130,861][876,1358]" />'
        "</node>"
        if has_image
        else ""
    )
    en_attr = "true" if publish_enabled else "false"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<hierarchy rotation="0">'
        '<node resource-id="com.halotimesgroup.vbap.app:id/design_bottom_sheet" class="android.widget.FrameLayout" bounds="[0,48][900,1600]">'
        '<node class="android.view.ViewGroup" content-desc="Hủy" clickable="true" enabled="true" bounds="[32,104][136,200]" />'
        '<node class="android.widget.TextView" text="Bài viết mới" bounds="[366,128][534,176]" />'
        f'<node class="android.view.ViewGroup" content-desc="Đăng" clickable="true" enabled="{en_attr}" bounds="[746,104][868,200]">'
        '<node class="android.widget.TextView" text="Đăng" bounds="[770,128][844,176]" />'
        "</node>"
        f'<node class="android.widget.EditText" text="{text}" focused="true" clickable="true" enabled="true" bounds="[32,224][868,845]" />'
        f"{img_block}"
        '<node class="android.view.ViewGroup" bounds="[0,48][900,144]" />'
        "</node>"
        "</hierarchy>"
    )


NEWSFEED_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<hierarchy rotation="0">'
    '<node class="android.view.ViewGroup" content-desc="Đăng gì đó để kiếm thêm bắp nào" clickable="true" enabled="true" bounds="[120,620][860,700]" />'
    "</hierarchy>"
)

TASK_POPUP_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<hierarchy rotation="0">'
    '<node class="android.widget.TextView" text="Chúc mừng! Bạn đã hoàn thành nhiệm vụ Đăng bài lần đầu" bounds="[100,600][800,720]" />'
    '<node class="android.view.ViewGroup" content-desc="Đóng" clickable="true" enabled="true" bounds="[300,1480][600,1550]" />'
    "</hierarchy>"
)


class _FakeMuMuForPost:
    def __init__(self, xml_fn):
        self._xml_fn = xml_fn
        self.taps: list[tuple[int, int]] = []
        self.pasted: list[str] = []
        self._lock = threading.Lock()
        self.native_clicks = 0
        self.ui = UIDriver(self)

    def connect(self, _inst) -> None:
        pass

    def get_current_focus(self, _serial: str) -> str:
        return "mCurrentFocus=Window{u2 u0 com.halotimesgroup.vbap.app/NewsfeedScreen}"

    def get_screen_size(self, _serial: str) -> tuple[int, int]:
        return (900, 1600)

    def _get_serial_lock(self, _serial: str) -> threading.Lock:
        return self._lock

    def get_u2_device(self, _serial: str):
        return None

    def dump_ui_xml(self, _serial: str, **_kwargs) -> str:
        return self._xml_fn()

    def adb_tap(self, _serial: str, x: int, y: int) -> None:
        self.taps.append((x, y))

    def input_unicode_text(self, _inst, text: str) -> None:
        self.pasted.append(text)


class TestCreatePostPublishVerification(unittest.TestCase):
    def setUp(self) -> None:
        self.inst = MuMuInstance(index=0, name="vbap1", adb_host="127.0.0.1", adb_port=16481, is_started=True)
        self.cfg = SmartMacroConfig(post_text=POEM, post_image_number=5)

    def test_01_inspect_composer_xml_extracts_safe_lower_bounds_below_overlay(self) -> None:
        st = _inspect_composer_xml(_make_composer_xml(), POEM, 1600)
        self.assertTrue(st["is_open"])
        self.assertFalse(st["has_task_popup"])
        self.assertTrue(st["has_text"])
        self.assertTrue(st["has_image"])
        self.assertTrue(st["publish_enabled"])
        self.assertIsNotNone(st["publish_safe_pt"])
        cx, cy = st["publish_safe_pt"]
        self.assertEqual(cx, 807)
        # Must stay strictly below the y<=144 top drag-handle overlay!
        self.assertGreater(cy, 155)
        self.assertLess(cy, 200)
        self.assertEqual(st["header_neutral_pt"], (450, 152))

    def test_02_swallowed_first_tap_retries_with_blur_and_publishes(self) -> None:
        """Simulates RN swallowing tap #1 while focused=true; attempt #2 blurs header + taps 'Đăng' and closes composer."""
        state = {"screen": "composer_ready"}

        def _xml() -> str:
            if state["screen"] == "composer_ready":
                return _make_composer_xml(text=POEM, has_image=True, publish_enabled=True)
            return TASK_POPUP_XML

        fake = _FakeMuMuForPost(_xml)
        orig_tap = fake.adb_tap

        def _tracked_tap(serial: str, x: int, y: int) -> None:
            orig_tap(serial, x, y)
            # First tap on 'Đăng' (807, 166) is swallowed; second tap after blur (450, 152) succeeds!
            publish_taps = [pt for pt in fake.taps if pt[0] > 740 and pt[1] < 210]
            if len(publish_taps) >= 2:
                state["screen"] = "popup"

        fake.adb_tap = _tracked_tap
        macro = VBAPSmartMacro(fake)
        macro.perf = {"poll_interval": 0.001, "action_delay": 0.001, "overlay_wait_after_task": 0.01}

        with patch("vbap_smart_macro.time.sleep", return_value=None):
            res = macro.create_post(self.inst, self.cfg)

        self.assertIn("Đã đăng bài", res)
        # Did NOT re-paste duplicate text when resuming composer with text+image already present
        self.assertEqual(fake.pasted, [])
        # Neutral header blur tap (450, 152) was executed before retry tap #2
        self.assertIn((450, 152), fake.taps)

    def test_03_never_false_succeeds_when_composer_stays_open(self) -> None:
        """If 'Bài viết mới' NEVER closes after all 4 publish attempts, create_post MUST raise MuMuError."""
        fake = _FakeMuMuForPost(lambda: _make_composer_xml(text=POEM, has_image=True, publish_enabled=True))
        macro = VBAPSmartMacro(fake)
        macro.perf = {"poll_interval": 0.001, "action_delay": 0.001, "overlay_wait_after_task": 0.01}

        t_now = [0.0]

        def _fast_mono() -> float:
            t_now[0] += 0.5
            return t_now[0]

        with (
            patch("vbap_smart_macro.time.sleep", return_value=None),
            patch("vbap_smart_macro.time.monotonic", side_effect=_fast_mono),
        ):
            with self.assertRaises(MuMuError) as ctx:
                macro.create_post(self.inst, self.cfg)
        self.assertIn("Bài viết mới", str(ctx.exception))

    def test_04_waits_patiently_during_upload_without_double_clicking(self) -> None:
        """When 'Đăng' turns enabled=false (uploading), waits for close instead of clicking a second time."""
        polls = {"n": 0, "tapped": False}

        def _xml() -> str:
            if not polls["tapped"]:
                return _make_composer_xml(text=POEM, has_image=True, publish_enabled=True)
            polls["n"] += 1
            if polls["n"] <= 3:
                return _make_composer_xml(text=POEM, has_image=True, publish_enabled=False)
            return NEWSFEED_XML

        fake = _FakeMuMuForPost(_xml)
        orig_tap = fake.adb_tap

        def _tap(serial: str, x: int, y: int) -> None:
            orig_tap(serial, x, y)
            polls["tapped"] = True

        fake.adb_tap = _tap
        macro = VBAPSmartMacro(fake)
        macro.perf = {"poll_interval": 0.001, "action_delay": 0.001, "overlay_wait_after_task": 0.01}

        with patch("vbap_smart_macro.time.sleep", return_value=None):
            res = macro.create_post(self.inst, self.cfg)

        self.assertIn("Đã đăng bài", res)
        # Strictly ONE tap on 'Đăng' — zero double-post!
        self.assertEqual(len(fake.taps), 1)

    def test_05_waits_for_pasted_text_in_xml_before_clicking_publish(self) -> None:
        """Never clicks 'Đăng' until EditText XML actually contains the pasted text (anti-race guard)."""
        state = {"pasted_polls": 0, "published": False}

        def _xml() -> str:
            if state["published"]:
                return NEWSFEED_XML
            if not fake.pasted:
                return _make_composer_xml(text="Nhập nội dung....", has_image=True, publish_enabled=True)
            state["pasted_polls"] += 1
            if state["pasted_polls"] < 2:
                # Simulate async IME lag where EditText is still empty right after input_unicode_text returns
                return _make_composer_xml(text="Nhập nội dung....", has_image=True, publish_enabled=True)
            return _make_composer_xml(text=POEM, has_image=True, publish_enabled=True)

        fake = _FakeMuMuForPost(_xml)
        orig_tap = fake.adb_tap

        def _tap(serial: str, x: int, y: int) -> None:
            orig_tap(serial, x, y)
            if x > 740 and y < 210:
                # Assert 'Đăng' was ONLY clicked AFTER EditText confirmed the poem text!
                self.assertGreaterEqual(state["pasted_polls"], 2)
                state["published"] = True

        fake.adb_tap = _tap
        macro = VBAPSmartMacro(fake)
        macro.perf = {"poll_interval": 0.001, "action_delay": 0.001, "overlay_wait_after_task": 0.01}

        with patch("vbap_smart_macro.time.sleep", return_value=None):
            res = macro.create_post(self.inst, self.cfg)

        self.assertIn("Đã đăng bài", res)
        self.assertEqual(fake.pasted, [POEM])


if __name__ == "__main__":
    unittest.main()

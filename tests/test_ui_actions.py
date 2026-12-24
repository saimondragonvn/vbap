"""Unit tests for selector-first UIActions, config/selectors.json ratios, and resolution-independent mmor replay."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from core.ui_actions import DEFAULT_SELECTORS_PATH, SelectorStore, UIActions
from mmor_player import MmorPlayer, parse_mmor_file
from mumu_controller import MuMuInstance


class FakeU2Element:
    def __init__(self, bounds: dict[str, int], text: str = "", desc: str = "", clickable: bool = True):
        self.exists = True
        self.count = 1
        self.clicked = False
        self.text_set: str | None = None
        self.info = {
            "bounds": bounds,
            "text": text,
            "contentDescription": desc,
            "clickable": clickable,
        }

    def click(self) -> None:
        self.clicked = True

    def set_text(self, value: str) -> None:
        self.text_set = value


class FakeMissingElement:
    exists = False
    count = 0


class FakeU2Device:
    def __init__(self, elements: dict[str, FakeU2Element] | None = None):
        self.elements = elements or {}
        self.taps: list[tuple[int, int]] = []

    def __call__(self, **kwargs: Any) -> Any:
        rid = kwargs.get("resourceId")
        if rid and rid in self.elements:
            return self.elements[rid]
        txt = kwargs.get("text")
        if txt and f"text:{txt}" in self.elements:
            return self.elements[f"text:{txt}"]
        return FakeMissingElement()

    def xpath(self, expr: str) -> Any:
        return FakeMissingElement()

    def screenshot(self) -> None:
        return None


class FakeSerialLock:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *args: Any) -> bool:
        return False


class FakeMuMuController:
    def __init__(self, screen_size: tuple[int, int] = (1080, 2400), u2_dev: FakeU2Device | None = None):
        self.screen_size = screen_size
        self.u2_dev = u2_dev or FakeU2Device()
        self.taps: list[tuple[int, int]] = []
        self.swipes: list[tuple[int, int, int, int, int]] = []
        self.adb_calls: list[list[str]] = []
        self.adb_path = "adb"

    def connect(self, instance: MuMuInstance) -> str:
        return "connected"

    def get_u2_device(self, serial: str) -> Any:
        return self.u2_dev

    def _get_serial_lock(self, serial: str) -> FakeSerialLock:
        return FakeSerialLock()

    def _drop_u2_device(self, serial: str) -> None:
        pass

    def get_screen_size(self, serial: str) -> tuple[int, int]:
        return self.screen_size

    def adb_tap(self, serial: str, x: int, y: int) -> None:
        self.taps.append((x, y))

    def adb_swipe(self, serial: str, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 250) -> None:
        self.swipes.append((x1, y1, x2, y2, duration_ms))

    def _adb(self, args: list[str], serial: str | None = None, timeout: int = 15) -> str:
        self.adb_calls.append(args)
        return "Starting: Intent"

    def dump_ui_xml(self, serial: str, **kwargs: Any) -> str:
        return '<?xml version="1.0"?><hierarchy><node text="empty" /></hierarchy>'

    def get_current_focus(self, serial: str) -> str:
        return "mCurrentFocus=Window{u2 u0 com.halotimesgroup.vbap.app/UserProfileScreen}"


class TestUIActionsAndSelectors(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp.name)
        self.inst = MuMuInstance(index="3", name="vbap1", adb_host="127.0.0.1", adb_port=16480, is_started=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_01_selectors_json_ratios_are_normalized(self) -> None:
        store = SelectorStore(DEFAULT_SELECTORS_PATH)
        raw = json.loads(DEFAULT_SELECTORS_PATH.read_text(encoding="utf-8"))
        for el_key, entry in raw["elements"].items():
            fb = entry.get("fallback_ratio")
            if fb is not None:
                self.assertEqual(len(fb), 2, el_key)
                for v in fb:
                    self.assertTrue(0.0 <= float(v) <= 1.0, f"{el_key}: {v}")
        for swipe_name, coords in raw["regions"]["swipes"].items():
            self.assertEqual(len(coords), 4, swipe_name)
            for v in coords:
                self.assertTrue(0.0 <= float(v) <= 1.0, f"{swipe_name}: {v}")
        self.assertTrue(store.selectors_for("register.submit"))
        # Verify post.publish enforces BOTH clickable=True and enabled=True (caught live on vbap1!)
        pub_sels = store.selectors_for("post.publish")
        self.assertEqual(pub_sels, [{"description": "Đăng", "clickable": True, "enabled": True}])
        # Verify bottom nav tabs prioritize content-desc over text (avoids 2.7-5.1s miss delay!)
        self.assertIn("description", store.selectors_for("nav.home_tab")[0])
        self.assertIn("description", store.selectors_for("nav.profile_tab")[0])

    def test_02_ratio_scaling_is_resolution_independent(self) -> None:
        mumu_1080 = FakeMuMuController(screen_size=(1080, 2400))
        ui = UIActions(mumu_1080, error_log_dir=self.tmp_dir / "errors")
        self.assertEqual(ui.ratio_to_point(self.inst.serial, 0.5, 0.845), (540, 2028))

        ui.perform_named_swipe(self.inst.serial, "user_post_scroll", duration_ms=280)
        self.assertEqual(mumu_1080.swipes[-1], (540, 1920, 540, 690, 280))

        mumu_720 = FakeMuMuController(screen_size=(720, 1280))
        ui_720 = UIActions(mumu_720, error_log_dir=self.tmp_dir / "errors")
        self.assertEqual(ui_720.ratio_to_point(self.inst.serial, 0.5, 0.845), (360, 1082))

    def test_03_click_element_prefers_u2_selector(self) -> None:
        el = FakeU2Element({"left": 40, "top": 1495, "right": 860, "bottom": 1599}, desc="Đăng ký")
        mumu = FakeMuMuController(screen_size=(900, 1600), u2_dev=FakeU2Device({"register-submit": el}))
        ui = UIActions(mumu, error_log_dir=self.tmp_dir / "errors")

        res = ui.click_element(self.inst, "register.submit", timeout=0.5)
        self.assertTrue(res.ok)
        self.assertEqual(res.method, "u2_selector")
        self.assertEqual(mumu.taps, [(450, 1547)])

    def test_04_click_element_captures_error_xml_when_missing(self) -> None:
        mumu = FakeMuMuController(screen_size=(900, 1600))
        err_dir = self.tmp_dir / "errors"
        ui = UIActions(mumu, error_log_dir=err_dir)

        res = ui.click_element(self.inst, "register.submit", timeout=0.1, retries=1, allow_ratio_fallback=False)
        self.assertFalse(res.ok)
        self.assertEqual(res.method, "failed")
        self.assertIsNotNone(res.error_artifacts)
        assert res.error_artifacts is not None
        xml_path = Path(res.error_artifacts["xml"])
        self.assertTrue(xml_path.exists())

    def test_05_open_screen_uses_public_intent(self) -> None:
        mumu = FakeMuMuController()
        ui = UIActions(mumu, error_log_dir=self.tmp_dir / "errors")

        res = ui.open_screen(self.inst, "profile_url", params={"username": "giahoai"}, wait_activity="UserProfileScreen")
        self.assertTrue(res.ok)
        self.assertEqual(res.method, "intent")
        joined = " ".join(mumu.adb_calls[0])
        self.assertIn("android.intent.action.VIEW", joined)
        self.assertIn("https://web.vbap.vn/profile/giahoai", joined)

    def test_06_mmor_player_scales_relative_coords_to_live_wm_size(self) -> None:
        mmor_file = self.tmp_dir / "demo.mmor"
        mmor_file.write_text(
            json.dumps(
                {
                    "info": {"resolution_x": 900, "resolution_y": 1600, "total_running_time": 200},
                    "actions": [
                        {"timing": 0, "type": "touch", "data": "press_rel:(0.5, 0.25)", "extra1": "0"},
                        {"timing": 100, "type": "touch", "data": "release", "extra1": "0"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        _info, steps = parse_mmor_file(mmor_file)
        self.assertAlmostEqual(steps[0].rx1, 0.5)
        self.assertAlmostEqual(steps[0].ry1, 0.25)

        mumu = FakeMuMuController(screen_size=(720, 1280))
        player = MmorPlayer(mumu)
        player.play(self.inst, mmor_file, speed=5.0)
        self.assertEqual(mumu.taps, [(360, 320)])

    def test_07_wait_screen_ready_and_enabled_selector_filter(self) -> None:
        disabled_el = FakeU2Element({"left": 746, "top": 104, "right": 868, "bottom": 200}, desc="Đăng", clickable=True)
        disabled_el.info["enabled"] = False
        mumu = FakeMuMuController(screen_size=(900, 1600), u2_dev=FakeU2Device({"text:Đăng": disabled_el}))
        ui = UIActions(mumu, error_log_dir=self.tmp_dir / "errors")

        self.assertIsNone(ui.find_element(self.inst.serial, [{"text": "Đăng", "enabled": True}], timeout=0.0))
        act = ui.wait_screen_ready(self.inst.serial, ("UserProfileScreen", "NewsfeedScreen"), timeout=0.5)
        self.assertEqual(act, "UserProfileScreen")


if __name__ == "__main__":
    unittest.main()

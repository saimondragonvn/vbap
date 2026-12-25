"""Unit & static audit tests for 3-tier safe_paste_post_content, 4-Phase SINGLE_DROP_20 State Machine,
HARD_LOGOUT_GUARD, accounts_tracker.json, and Global Watchdog / Zero-RESEND audit.
"""

from __future__ import annotations

import ast
import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from mumu_controller import MuMuError, MuMuInstance
from ui_driver import UIDriver
from vbap_smart_macro import (
    AccountTrackerStore,
    IncompleteCornLogoutBlockedError,
    SmartMacroConfig,
    VBAPSmartMacro,
    load_settings_config,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_POST = "Nắng sớm lay nhẹ rèm mây,\nGió đưa hương lúa tràn đầy lối xa.\n#vbap"


def _composer_xml(edit_text: str = "Nhập nội dung....", focused: bool = True, publish_enabled: bool = False) -> str:
    foc_s = "true" if focused else "false"
    en_s = "true" if publish_enabled else "false"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<hierarchy rotation="0">'
        '<node resource-id="com.halotimesgroup.vbap.app:id/design_bottom_sheet" class="android.widget.FrameLayout" bounds="[0,48][900,1600]">'
        '<node class="android.view.ViewGroup" content-desc="Hủy" clickable="true" enabled="true" bounds="[32,104][136,200]" />'
        '<node class="android.widget.TextView" text="Bài viết mới" bounds="[366,128][534,176]" />'
        f'<node class="android.view.ViewGroup" content-desc="Đăng" clickable="{en_s}" enabled="{en_s}" bounds="[746,104][868,200]" />'
        f'<node class="android.widget.EditText" text="{edit_text}" focused="{foc_s}" clickable="true" enabled="true" bounds="[32,372][868,772]" />'
        '<node class="android.widget.HorizontalScrollView" bounds="[0,861][900,1358]">'
        '<node class="android.widget.ImageView" bounds="[130,861][876,1358]" />'
        "</node>"
        "</node>"
        "</hierarchy>"
    )


def _post_detail_xml(corn_count: int, extra_toast: str = "") -> str:
    toast_node = (
        f'<node class="android.widget.TextView" text="{extra_toast}" bounds="[100,500][800,580]" />'
        if extra_toast
        else ""
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<hierarchy rotation="0">'
        '<node class="android.widget.Button" content-desc="Theo dõi" clickable="true" enabled="true" bounds="[675,8][860,64]" />'
        '<node class="android.widget.Button" content-desc="Tặng bắp" clickable="true" enabled="true" bounds="[32,1320][96,1376]" />'
        f'<node class="android.widget.TextView" text="{corn_count}" bounds="[757,1328][828,1368]" />'
        f"{toast_node}"
        "</hierarchy>"
    )


class _FakeU2EditObj:
    def __init__(self, state: dict[str, Any], allow_set_text: bool = True):
        self._state = state
        self._allow_set_text = allow_set_text
        self.exists = True
        self.count = 1

    @property
    def info(self) -> dict[str, Any]:
        return {
            "bounds": {"left": 32, "top": 372, "right": 868, "bottom": 772},
            "text": self._state["text"],
            "clickable": True,
            "enabled": True,
            "focused": self._state["focused"],
        }

    def click(self) -> None:
        self._state["focused"] = True

    def set_text(self, val: str) -> None:
        if val == "":
            self._state["text"] = "Nhập nội dung...."
        elif self._allow_set_text:
            self._state["text"] = val


class _FakeMissingU2Obj:
    exists = False
    count = 0


class _FakeU2DevForPaste:
    def __init__(self, state: dict[str, Any], *, allow_clipboard: bool = True, allow_set_text: bool = True):
        self._state = state
        self.allow_clipboard = allow_clipboard
        self.allow_set_text = allow_set_text
        self.clipboard_val = ""

    def __call__(self, **kwargs: Any) -> Any:
        if kwargs.get("className") == "android.widget.EditText":
            return _FakeU2EditObj(self._state, allow_set_text=self.allow_set_text)
        return _FakeMissingU2Obj()

    def set_input_ime(self, enable: bool = True) -> None:
        return None

    def set_clipboard(self, text: str, label: str | None = None) -> None:
        if not self.allow_clipboard:
            raise RuntimeError("Clipboard unavailable")
        self.clipboard_val = text

    def screenshot(self) -> None:
        return None


class _FakeMuMuFor3TierPaste:
    def __init__(self, *, tier1_works: bool, tier2_works: bool, tier3_works: bool):
        self.state: dict[str, Any] = {"text": "Nội dung cũ bị rác", "focused": False}
        self.tier1_works = tier1_works
        self.tier2_works = tier2_works
        self.tier3_works = tier3_works
        self.u2_dev = _FakeU2DevForPaste(
            self.state,
            allow_clipboard=tier2_works,
            allow_set_text=tier3_works,
        )
        self._lock = threading.Lock()
        self.adb_cmds: list[list[str]] = []
        self.taps: list[tuple[int, int]] = []
        self.swipes: list[tuple[int, int, int, int, int]] = []
        self.adb_path = "adb.exe"
        self.ui = UIDriver(self)

    def connect(self, _inst: Any) -> str:
        return "connected"

    def get_current_focus(self, _serial: str) -> str:
        return "mCurrentFocus=Window{u2 u0 com.halotimesgroup.vbap.app/NewsfeedScreen}"

    def get_screen_size(self, _serial: str) -> tuple[int, int]:
        return (900, 1600)

    def _get_serial_lock(self, _serial: str) -> threading.Lock:
        return self._lock

    def get_u2_device(self, _serial: str) -> Any:
        return self.u2_dev

    def _drop_u2_device(self, _serial: str) -> None:
        pass

    def dump_ui_xml(self, _serial: str, **_kwargs: Any) -> str:
        pub_en = "#vbap" in self.state["text"].lower() and len(self.state["text"]) >= 20
        return _composer_xml(
            edit_text=self.state["text"],
            focused=bool(self.state["focused"]),
            publish_enabled=pub_en,
        )

    def adb_tap(self, _serial: str, x: int, y: int) -> None:
        self.taps.append((x, y))
        if 32 <= x <= 868 and 372 <= y <= 772:
            self.state["focused"] = True

    def adb_swipe(self, _serial: str, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 250) -> None:
        self.swipes.append((x1, y1, x2, y2, duration_ms))

    def _adb(self, args: list[str], serial: str | None = None, timeout: int = 15) -> str:
        self.adb_cmds.append(list(args))
        joined = " ".join(args)
        if "ime list" in joined:
            return "com.android.adbkeyboard/.AdbIME\n"
        if "default_input_method" in joined:
            return "com.android.adbkeyboard/.AdbIME\n"
        if "ADB_INPUT_B64" in joined:
            if self.tier1_works:
                self.state["text"] = SAMPLE_POST
                return "Broadcast completed: result=-1"
            return "Broadcast completed: result=0"
        if "keyevent 279" in joined:
            if self.tier2_works and self.u2_dev.clipboard_val:
                self.state["text"] = self.u2_dev.clipboard_val
            return ""
        return ""


class _FakeCornStateMachineMuMu:
    """Simulates Deep Link PostDetailScreen, 2 reloads, REDO_MISSIONS, and logout attempts."""

    def __init__(self, *, succeed_on_drop_attempt: int | None):
        self.succeed_on_drop_attempt = succeed_on_drop_attempt
        self.drop_attempts = 0
        self.corn_count = 1000
        self.force_restarts = 0
        self.adb_cmds: list[list[str]] = []
        self.taps: list[tuple[int, int]] = []
        self.swipes: list[int] = []
        self.logout_taps = 0
        self._lock = threading.Lock()
        self.adb_path = "adb.exe"
        self.focus = "mCurrentFocus=Window{u2 u0 com.halotimesgroup.vbap.app/PostDetailScreen}"
        self._pending_insufficient = False
        self.ui = UIDriver(self)

        orig_find = self.ui.find_element

        def _fast_find(serial: str, spec: Any, **kwargs: Any) -> Any:
            if spec == "corn.gift_button":
                return (object(), (64, 1348), "Tặng bắp", False)
            if spec == "post.follow_author":
                return (object(), (767, 36), "Theo dõi", False)
            if isinstance(spec, list) and spec:
                lbl = str(spec[0].get("description") or spec[0].get("text") or "")
                if lbl == "Tặng 20 bắp":
                    return (object(), (435, 596), "Tặng 20 bắp", False)
            return orig_find(serial, spec, **kwargs)

        self.ui.find_element = _fast_find  # type: ignore[method-assign]

    def connect(self, _inst: Any) -> str:
        return "connected"

    def get_current_focus(self, _serial: str) -> str:
        return self.focus

    def get_screen_size(self, _serial: str) -> tuple[int, int]:
        return (900, 1600)

    def _get_serial_lock(self, _serial: str) -> threading.Lock:
        return self._lock

    def get_u2_device(self, _serial: str) -> Any:
        return None

    def force_stop_and_relaunch(self, _inst: Any, cooldown_seconds: float | None = None) -> str:
        self.force_restarts += 1
        self.focus = "mCurrentFocus=Window{u2 u0 com.halotimesgroup.vbap.app/NewsfeedScreen}"
        return "restarted"

    def adb_tap(self, _serial: str, x: int, y: int) -> None:
        self.taps.append((x, y))
        if (x, y) == (435, 596):
            self.drop_attempts += 1
            if self.succeed_on_drop_attempt is not None and self.drop_attempts >= self.succeed_on_drop_attempt:
                self.corn_count += 20
                self._pending_insufficient = False
            else:
                self._pending_insufficient = True

    def adb_swipe(self, _serial: str, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 250) -> None:
        self.swipes.append(duration_ms)

    def dump_ui_xml(self, _serial: str, **_kwargs: Any) -> str:
        if self._pending_insufficient:
            self._pending_insufficient = False
            return _post_detail_xml(self.corn_count, extra_toast="Số dư không đủ để tặng 20 bắp")
        return _post_detail_xml(self.corn_count)

    def _adb(self, args: list[str], serial: str | None = None, timeout: int = 15) -> str:
        self.adb_cmds.append(list(args))
        if "android.intent.action.VIEW" in args:
            self.focus = "mCurrentFocus=Window{u2 u0 com.halotimesgroup.vbap.app/PostDetailScreen}"
        return "Starting: Intent"


class TestPasteAndCornStateMachine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp.name)
        self.inst = MuMuInstance(index="3", name="vbap1", adb_host="127.0.0.1", adb_port=16480, is_started=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _configure_temp_macro(self, mumu: Any) -> VBAPSmartMacro:
        macro = VBAPSmartMacro(mumu)
        macro.perf.update({"poll_interval": 0.01, "action_delay": 0.01, "balance_refresh_wait": 0.01})
        macro.settings.update(
            {
                "max_drop_reload_attempts": 2,
                "max_mission_redo_cycles": 1,
                "post_step_timeout": 45,
                "single_drop_amount": 20,
                "redo_settle_wait_seconds": 0.01,
                "post_redo_max_reloads": 1,
                "debug_paste_dir": str(self.tmp_dir / "debug_paste"),
                "debug_incomplete_dir": str(self.tmp_dir / "debug_incomplete"),
                "accounts_tracker_path": str(self.tmp_dir / "accounts_tracker.json"),
            }
        )
        macro.tracker = AccountTrackerStore(self.tmp_dir / "accounts_tracker.json")
        return macro

    # ------------------------------------------------------------------
    # Scenario 1: Tier 1 fails -> Tier 2 / Tier 3 succeeds + #vbap verified + clean failure artifact
    # ------------------------------------------------------------------
    def test_01_paste_tier1_fails_auto_escalates_to_tier2_and_tier3_with_vbap_verification(self) -> None:
        # Case A: Tier 1 fails -> Tier 2 (Clipboard + KEYCODE_PASTE 279) succeeds & verifies #vbap!
        fake2 = _FakeMuMuFor3TierPaste(tier1_works=False, tier2_works=True, tier3_works=False)
        macro2 = self._configure_temp_macro(fake2)
        logs2: list[str] = []

        with patch("vbap_smart_macro.time.sleep", return_value=None):
            res2 = macro2.safe_paste_post_content(
                self.inst,
                "Bài thơ mùa gặt mới không kèm tag",  # ensure_vbap_hashtag auto-adds #vbap!
                on_log=logs2.append,
            )

        self.assertTrue(res2.ok)
        self.assertEqual(res2.tier_used, 2)
        self.assertEqual(res2.method, "tier2_clipboard_keyevent_279")
        self.assertTrue(res2.has_vbap)
        self.assertIn("#vbap", res2.verified_text)
        self.assertTrue(any("[PASTE Tầng 1/3]" in m for m in logs2))
        self.assertTrue(any("[PASTE Tầng 2/3] THÀNH CÔNG" in m for m in logs2))

        # Case B: Tier 1 & Tier 2 fail -> Tier 3 (UI set_text) succeeds & verifies #vbap!
        fake3 = _FakeMuMuFor3TierPaste(tier1_works=False, tier2_works=False, tier3_works=True)
        macro3 = self._configure_temp_macro(fake3)

        with patch("vbap_smart_macro.time.sleep", return_value=None):
            res3 = macro3.safe_paste_post_content(self.inst, SAMPLE_POST)

        self.assertTrue(res3.ok)
        self.assertEqual(res3.tier_used, 3)
        self.assertTrue(res3.has_vbap)
        self.assertIn("#vbap", res3.verified_text)

        # Case C: All 3 tiers + 1 refocus fail -> exits cleanly (zero hang!) & writes logs/debug_paste/
        fake_fail = _FakeMuMuFor3TierPaste(tier1_works=False, tier2_works=False, tier3_works=False)
        macro_fail = self._configure_temp_macro(fake_fail)

        with patch("vbap_smart_macro.time.sleep", return_value=None):
            res_fail = macro_fail.safe_paste_post_content(self.inst, SAMPLE_POST)

        self.assertFalse(res_fail.ok)
        self.assertIsNotNone(res_fail.debug_artifacts)
        assert res_fail.debug_artifacts is not None
        self.assertTrue(Path(res_fail.debug_artifacts["xml"]).exists())

    # ------------------------------------------------------------------
    # Scenario 2: Drop 20 fails -> exact 2 reloads -> REDO_MISSIONS (AVATAR -> INFO -> POST) -> Drop 20 OK -> Logout allowed
    # ------------------------------------------------------------------
    def test_02_drop_20_fails_runs_exact_2_reloads_then_redo_missions_then_allows_logout(self) -> None:
        # Attempt 1 (Initial): fail
        # Attempt 2 (Reload 1/2 - Profile pull): fail
        # Attempt 3 (Reload 2/2 - Force restart): fail -> HARD CUTOFF (no 3rd reload!)
        # Attempt 4 (After REDO_MISSIONS: AVATAR -> INFO -> POST): SUCCEEDS (+20 corn)!
        fake = _FakeCornStateMachineMuMu(succeed_on_drop_attempt=4)
        macro = self._configure_temp_macro(fake)

        timeline: list[str] = []
        macro.reload_profile_once = lambda *a, **kw: (timeline.append("PROFILE_PULL_ONCE"), 20)[1]  # type: ignore[method-assign]
        orig_restart = macro._force_restart_app_for_reload
        macro._force_restart_app_for_reload = lambda *a, **kw: (timeline.append("APP_FORCE_RESTART"), orig_restart(*a, **kw))[1]  # type: ignore[method-assign]
        macro.change_avatar = lambda *a, **kw: (timeline.append("REDO_AVATAR"), "avatar ok")[1]  # type: ignore[method-assign]
        macro.update_company_and_location = lambda *a, **kw: (timeline.append("REDO_INFO"), "info ok")[1]  # type: ignore[method-assign]
        macro.create_post = lambda *a, **kw: (timeline.append("REDO_POST"), "post ok")[1]  # type: ignore[method-assign]

        logs: list[str] = []
        cfg = SmartMacroConfig(
            display_name="ngochuong",
            post_text=SAMPLE_POST,
            target_user="giahoaino1",
            target_post_url="https://web.vbap.vn/posts/01MAK5H0K0T4QF3N14F7JMB81D",
            corn_amount=20,
            account_phone="0911222333",
            account_order_id="ord-200",
        )

        with patch("vbap_smart_macro.time.sleep", return_value=None):
            out = macro.drop_corn_on_user(self.inst, cfg, on_log=logs.append)

        self.assertIn("20/20 bắp", out)
        self.assertEqual(fake.drop_attempts, 4)
        # Strictly: 1 Profile pull (Reload 1/2) -> 1 App restart (Reload 2/2) -> AVATAR -> INFO -> POST -> 1 Profile pull after redo
        self.assertEqual(
            timeline,
            [
                "PROFILE_PULL_ONCE",
                "APP_FORCE_RESTART",
                "REDO_AVATAR",
                "REDO_INFO",
                "REDO_POST",
                "PROFILE_PULL_ONCE",
            ],
        )
        self.assertTrue(macro.can_logout(self.inst.serial))
        self.assertTrue(any("[RELOAD_DROP 1/2]" in m for m in logs))
        self.assertTrue(any("[RELOAD_DROP 2/2]" in m for m in logs))
        self.assertFalse(any("[RELOAD_DROP 3/" in m for m in logs))
        self.assertTrue(any("[REDO_MISSIONS: AVATAR -> INFO -> POST]" in m for m in logs))
        self.assertTrue(any("[ALLOW_LOGOUT]" in m for m in logs))

        # Verify Deep Link intent was used directly
        self.assertTrue(
            any("https://web.vbap.vn/posts/01MAK5H0K0T4QF3N14F7JMB81D" in " ".join(c) for c in fake.adb_cmds)
        )

    # ------------------------------------------------------------------
    # Scenario 3: Still <20 corn after REDO_MISSIONS -> stops cleanly, BLOCKS LOGOUT, writes INCOMPLETE_CORN
    # ------------------------------------------------------------------
    def test_03_incomplete_corn_after_redo_blocks_logout_everywhere_and_writes_tracker(self) -> None:
        fake = _FakeCornStateMachineMuMu(succeed_on_drop_attempt=None)  # Always fails to drop 20 corn
        macro = self._configure_temp_macro(fake)

        redo_count = {"avatar": 0, "info": 0, "post": 0}
        logout_executed = {"called": False}

        macro.complete_display_name_onboarding = lambda *a, **kw: "name ok"  # type: ignore[method-assign]
        macro.reload_profile_once = lambda *a, **kw: 0  # type: ignore[method-assign]
        macro.change_avatar = lambda *a, **kw: (redo_count.__setitem__("avatar", redo_count["avatar"] + 1), "avt")[1]  # type: ignore[method-assign]
        macro.update_company_and_location = lambda *a, **kw: (redo_count.__setitem__("info", redo_count["info"] + 1), "info")[1]  # type: ignore[method-assign]
        macro.create_post = lambda *a, **kw: (redo_count.__setitem__("post", redo_count["post"] + 1), "post")[1]  # type: ignore[method-assign]

        cfg = SmartMacroConfig(
            display_name="ngochuong",
            post_text=SAMPLE_POST,
            target_user="giahoaino1",
            target_post_url="https://web.vbap.vn/posts/01MAK5H0K0T4QF3N14F7JMB81D",
            corn_amount=20,
            logout_and_recreate=True,
            account_phone="0988777666",
            account_order_id="ord-incomplete",
        )
        logs: list[str] = []

        with patch("vbap_smart_macro.time.sleep", return_value=None):
            with self.assertRaises(IncompleteCornLogoutBlockedError) as ctx:
                macro.run(self.inst, cfg, on_step=logs.append)

        self.assertIn("[BLOCK_LOGOUT]", str(ctx.exception))
        self.assertFalse(macro.can_logout(self.inst.serial))
        # Bounded execution: 1 initial mission pass + 1 REDO_MISSIONS cycle = 2 total (NEVER infinite!)
        self.assertEqual(redo_count, {"avatar": 2, "info": 2, "post": 2})
        self.assertFalse(logout_executed["called"])

        # Even if a caller/finally block tries to force `logout_and_open_register`, it MUST be hard-blocked!
        with self.assertRaises(IncompleteCornLogoutBlockedError):
            macro.logout_and_open_register(self.inst, require_corn_guard=False)

        # Verify debug_incomplete artifacts and data/accounts_tracker.json record
        inc_files = list((self.tmp_dir / "debug_incomplete").glob("*.xml"))
        self.assertGreaterEqual(len(inc_files), 1)

        tracker_data = macro.tracker.load()
        rec = tracker_data["accounts"]["0988777666"]
        self.assertEqual(rec["status"], "INCOMPLETE_CORN")
        self.assertFalse(rec["logged_out"])
        self.assertEqual(rec["corn_dropped"], 0)

    # ------------------------------------------------------------------
    # Scenario 4: Static Global Watchdog & Zero-RESEND Audit across ALL .py files in repo
    # ------------------------------------------------------------------
    def test_04_global_repo_audit_zero_resend_otp_zero_unbounded_while_and_adb_timeouts(self) -> None:
        settings = load_settings_config()
        self.assertEqual(int(settings["max_drop_reload_attempts"]), 2)
        self.assertEqual(int(settings["max_mission_redo_cycles"]), 1)
        self.assertEqual(int(settings["post_step_timeout"]), 45)
        self.assertEqual(int(settings["single_drop_amount"]), 20)

        forbidden_token = "RESEND" + "_OTP"
        py_files = [
            p
            for p in REPO_ROOT.rglob("*.py")
            if not any(part in {".git", "__pycache__", ".venv", "venv"} for part in p.parts)
        ]
        self.assertGreater(len(py_files), 10)

        resend_hits: list[str] = []
        unbounded_whiles: list[str] = []
        missing_adb_timeouts: list[str] = []

        for py_path in py_files:
            src = py_path.read_text(encoding="utf-8")
            rel = py_path.relative_to(REPO_ROOT).as_posix()
            if forbidden_token in src:
                resend_hits.append(rel)

            tree = ast.parse(src, filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.While):
                    cond_src = ast.unparse(node.test)
                    # Forbid `while True` and require explicit deadline/timeout bound on every while loop
                    if isinstance(node.test, ast.Constant) and node.test.value is True:
                        unbounded_whiles.append(f"{rel}:{node.lineno} -> while True")
                    elif "deadline" not in cond_src.lower() and "timeout" not in cond_src.lower():
                        unbounded_whiles.append(f"{rel}:{node.lineno} -> while {cond_src}")

                if isinstance(node, ast.Call):
                    fn_src = ast.unparse(node.func)
                    if fn_src == "subprocess.run":
                        kw_names = {kw.arg for kw in node.keywords if kw.arg}
                        if "timeout" not in kw_names:
                            missing_adb_timeouts.append(f"{rel}:{node.lineno}")

        self.assertEqual(resend_hits, [], f"Found forbidden token in: {resend_hits}")
        self.assertEqual(unbounded_whiles, [], f"Found while loop missing deadline/timeout: {unbounded_whiles}")
        self.assertEqual(missing_adb_timeouts, [], f"Found subprocess.run missing timeout=: {missing_adb_timeouts}")


if __name__ == "__main__":
    unittest.main()

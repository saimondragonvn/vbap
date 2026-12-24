"""Unit tests for CheckpointStore, 4-tier RecoveryRunner, Idempotency guards, and UIDriver screen detection."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from mumu_controller import MuMuInstance
from recovery_runner import CheckpointStore, RecoveryConfig, RecoveryRunner, StepSpec
from ui_driver import UIDriver


class FakeDriver:
    """Mock UIDriver simulating popups, lag on N-1, lost screens, and Tier-4 artifact dumps."""

    def __init__(self, screens: list[str] | None = None, popups: list[list[str]] | None = None):
        self._screens = list(screens or ["NEWSFEED"])
        self._popups = list(popups or [])
        self.dismiss_calls = 0
        self.back_calls = 0
        self.relaunch_calls = 0
        self.saved_artifacts: list[tuple[str, str, str]] = []

    def detect_current_screen(self, serial: str, *, xml_text: str | None = None, read_xml: bool = True) -> str:
        if len(self._screens) > 1:
            return self._screens.pop(0)
        return self._screens[0]

    def dismiss_blocking_popups(self, serial: str, *, max_attempts: int = 2) -> list[str]:
        self.dismiss_calls += 1
        if self._popups:
            return self._popups.pop(0)
        return []

    def press_back_ui(self, serial: str) -> bool:
        self.back_calls += 1
        return True

    def relaunch_app(self, instance: MuMuInstance, timeout: float = 8.0) -> Any:
        self.relaunch_calls += 1
        return None

    def save_step_error_artifacts(
        self,
        serial: str,
        device_id: str,
        step_name: str,
        error_message: str = "",
        *,
        error_log_dir: str | Path | None = None,
    ) -> dict[str, str]:
        folder = Path(error_log_dir or "logs/errors") / f"{device_id}_{step_name}"
        folder.mkdir(parents=True, exist_ok=True)
        xml_p = folder / "mock_ui.xml"
        png_p = folder / "mock_screen.png"
        xml_p.write_text("<hierarchy />", encoding="utf-8")
        png_p.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.saved_artifacts.append((device_id, step_name, error_message))
        return {"dir": str(folder), "xml": str(xml_p), "png": str(png_p)}


class _StubMuMu:
    def __init__(self, focus: str, xml: str):
        self.focus = focus
        self.xml = xml
        self.adb_path = "adb"

    def get_current_focus(self, serial: str) -> str:
        return self.focus

    def dump_ui_xml(self, serial: str, **kwargs: Any) -> str:
        return self.xml


class TestRecoveryRunner(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp.name)
        self.inst = MuMuInstance(index="3", name="vbap1", adb_host="127.0.0.1", adb_port=16480, is_started=True)
        self.cfg = RecoveryConfig(
            max_retries=3,
            step_timeout_seconds=10.0,
            max_back_presses=2,
            popup_retry_delay_seconds=0.0,
            step_retry_delay_seconds=0.0,
            relaunch_on_lost=True,
            checkpoint_dir=str(self.tmp_dir / "checkpoints"),
            error_log_dir=str(self.tmp_dir / "errors"),
        )
        self.store = CheckpointStore(self.cfg.checkpoint_dir)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_01_tier1_popup_guard_recovers_and_succeeds(self) -> None:
        driver = FakeDriver(popups=[["Bỏ qua"]])
        runner = RecoveryRunner(driver, config=self.cfg, checkpoint_store=self.store, sleep_fn=lambda _s: None)
        calls = {"n": 0}

        def step_fn() -> str:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("Element blocked by overlay")
            return "Avatar OK"

        res = runner.run_steps(
            self.inst,
            [StepSpec(name="STEP_2_AVATAR_DONE", action_fn=step_fn)],
        )
        self.assertTrue(res.ok)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(driver.dismiss_calls, 1)
        self.assertTrue(self.store.is_done("vbap1", "STEP_2_AVATAR_DONE"))

    def test_02_tier2_rollback_to_prev_step_on_lag(self) -> None:
        driver = FakeDriver(screens=["PROFILE"])
        runner = RecoveryRunner(driver, config=self.cfg, checkpoint_store=self.store, sleep_fn=lambda _s: None)
        order: list[str] = []
        s2_calls = {"n": 0}

        def s1() -> str:
            order.append("S1")
            return "s1 ok"

        def s2() -> str:
            order.append("S2")
            s2_calls["n"] += 1
            if s2_calls["n"] == 1:
                raise RuntimeError("Still on PROFILE because lag swallowed tap")
            return "s2 ok"

        res = runner.run_steps(
            self.inst,
            [
                StepSpec(name="STEP_2_AVATAR_DONE", action_fn=s1),
                StepSpec(
                    name="STEP_3_PROFILE_EDIT_DONE",
                    action_fn=s2,
                    expected_screens=("EDIT_PROFILE",),
                    prev_screens=("PROFILE",),
                    prev_step_name="STEP_2_AVATAR_DONE",
                ),
            ],
        )
        self.assertTrue(res.ok)
        # Expect: S1 -> S2 (fail on PROFILE) -> Tier 2 re-runs S1 -> S2 (succeeds)
        self.assertEqual(order, ["S1", "S2", "S1", "S2"])

    def test_03_tier3_lost_screen_presses_back_then_relaunches(self) -> None:
        # First detect_current_screen sees UNKNOWN, 2 backs still UNKNOWN -> triggers relaunch!
        driver = FakeDriver(screens=["UNKNOWN", "UNKNOWN", "UNKNOWN", "NEWSFEED"])
        runner = RecoveryRunner(driver, config=self.cfg, checkpoint_store=self.store, sleep_fn=lambda _s: None)
        attempts = {"n": 0}

        def s1() -> str:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("Unexpected screen")
            return "recovered"

        res = runner.run_steps(
            self.inst,
            [StepSpec(name="STEP_4_POST_DONE", action_fn=s1, expected_screens=("NEWSFEED", "COMPOSER_NEW_POST"))],
        )
        self.assertTrue(res.ok)
        self.assertEqual(driver.back_calls, 2)
        self.assertEqual(driver.relaunch_calls, 1)

    def test_04_tier4_circuit_breaker_saves_artifacts_and_halts_only_this_device(self) -> None:
        driver = FakeDriver(screens=["NEWSFEED"])
        runner = RecoveryRunner(driver, config=self.cfg, checkpoint_store=self.store, sleep_fn=lambda _s: None)
        calls = {"n": 0}

        def always_fail() -> str:
            calls["n"] += 1
            raise RuntimeError("Button missing permanently")

        res = runner.run_steps(
            self.inst,
            [StepSpec(name="STEP_2_AVATAR_DONE", action_fn=always_fail)],
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.failed_step, "STEP_2_AVATAR_DONE")
        self.assertEqual(calls["n"], 3)  # exact max_retries=3
        self.assertEqual(len(driver.saved_artifacts), 1)
        assert res.error_artifacts is not None
        folder = Path(res.error_artifacts["dir"])
        self.assertEqual(folder.name, "vbap1_STEP_2_AVATAR_DONE")
        self.assertTrue(Path(res.error_artifacts["xml"]).exists())
        self.assertTrue(Path(res.error_artifacts["png"]).exists())

    def test_05_checkpoint_resume_skips_completed_steps(self) -> None:
        self.store.mark_done("vbap1", "STEP_1_DISPLAY_NAME_DONE", detail="done earlier")
        driver = FakeDriver()
        runner = RecoveryRunner(driver, config=self.cfg, checkpoint_store=self.store, sleep_fn=lambda _s: None)
        ran: list[str] = []

        res = runner.run_steps(
            self.inst,
            [
                StepSpec(name="STEP_1_DISPLAY_NAME_DONE", action_fn=lambda: (ran.append("S1"), "ok")[1]),
                StepSpec(name="STEP_2_AVATAR_DONE", action_fn=lambda: (ran.append("S2"), "ok")[1]),
            ],
            resume=True,
        )
        self.assertTrue(res.ok)
        self.assertEqual(ran, ["S2"])
        self.assertEqual(res.skipped_checkpoints, ("STEP_1_DISPLAY_NAME_DONE",))

    def test_06_idempotency_guard_prevents_double_post_on_timeout(self) -> None:
        driver = FakeDriver()
        runner = RecoveryRunner(driver, config=self.cfg, checkpoint_store=self.store, sleep_fn=lambda _s: None)
        post_submitted = {"count": 0, "done": False}

        def submit_post() -> str:
            post_submitted["count"] += 1
            # Simulate server accepting the post, then UI throwing timeout
            post_submitted["done"] = True
            raise TimeoutError("Read timeout after tapping Đăng")

        res = runner.run_steps(
            self.inst,
            [
                StepSpec(
                    name="STEP_4_POST_DONE",
                    action_fn=submit_post,
                    is_done_check=lambda: post_submitted["done"],
                    sensitive=True,
                )
            ],
        )
        self.assertTrue(res.ok)
        # MUST NOT submit a second time!
        self.assertEqual(post_submitted["count"], 1)
        self.assertTrue(self.store.is_done("vbap1", "STEP_4_POST_DONE"))

    def test_07_ui_driver_detect_current_screen_prioritizes_overlays(self) -> None:
        stub = _StubMuMu(
            focus="mCurrentFocus=Window{u2 u0 com.halotimesgroup.vbap.app/NewsfeedScreen}",
            xml='<?xml version="1.0"?><hierarchy><node text="Bạn đã hoàn thành nhiệm vụ" /></hierarchy>',
        )
        drv = UIDriver(stub, error_log_dir=self.tmp_dir / "errors")
        self.assertEqual(drv.detect_current_screen("127.0.0.1:16480"), "POPUP_TASK_COMPLETE")

        stub.xml = '<?xml version="1.0"?><hierarchy><node text="Hoàn thiện hồ sơ của bạn" /></hierarchy>'
        self.assertEqual(drv.detect_current_screen("127.0.0.1:16480"), "POPUP_COMPLETE_PROFILE")

        stub.xml = '<?xml version="1.0"?><hierarchy><node text="Home feed" /></hierarchy>'
        self.assertEqual(drv.detect_current_screen("127.0.0.1:16480"), "NEWSFEED")

        # Verify config/recovery.json loads cleanly
        loaded = RecoveryConfig.load()
        self.assertEqual(loaded.max_retries, 3)
        self.assertEqual(loaded.max_back_presses, 4)
        self.assertIn("STEP_4_POST_DONE", loaded.checkpoints)
        self.assertTrue(loaded.policy_for("STEP_4_POST_DONE").sensitive)
        self.assertTrue(loaded.policy_for("STEP_5_CORN_DONE").sensitive)
        self.assertTrue(loaded.anr_recovery_enabled)

    def test_08_anr_detection_and_tier0_recovery(self) -> None:
        # 1) UIDriver prioritizes APP_NOT_RESPONDING from focus or XML (even over normal activity)
        stub = _StubMuMu(
            focus="mCurrentFocus=Window{4cc3f52 u0 Application Not Responding: com.halotimesgroup.vbap.app}",
            xml='<?xml version="1.0"?><hierarchy><node text="VBAP không phản hồi" /></hierarchy>',
        )
        drv = UIDriver(stub, error_log_dir=self.tmp_dir / "errors")
        self.assertEqual(drv.detect_current_screen("127.0.0.1:16480", read_xml=False), "APP_NOT_RESPONDING")

        stub.focus = "mCurrentFocus=Window{u0 com.halotimesgroup.vbap.app/RegisterScreen}"
        stub.xml = '<?xml version="1.0"?><hierarchy><node resource-id="android:id/aerr_wait" text="Chờ" /></hierarchy>'
        self.assertEqual(drv.detect_current_screen("127.0.0.1:16480"), "APP_NOT_RESPONDING")

        # 2) Tier 0 ANR Guard fires BEFORE Tier 1 Popup Guard and recovers step
        class _AnrFakeDriver(FakeDriver):
            def __init__(self) -> None:
                super().__init__(screens=["APP_NOT_RESPONDING", "NEWSFEED"])
                self.anr_calls = 0

            def handle_anr_if_present(self, instance: MuMuInstance, *, force_close: bool = False) -> str | None:
                self.anr_calls += 1
                return "anr_wait_recovered"

        anr_drv = _AnrFakeDriver()
        runner = RecoveryRunner(anr_drv, config=self.cfg, checkpoint_store=self.store, sleep_fn=lambda _s: None)
        calls = {"n": 0}

        def step_fn() -> str:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("dump_ui_xml timeout [ANR: Ứng dụng không phản hồi]")
            return "recovered after ANR"

        res = runner.run_steps(self.inst, [StepSpec(name="STEP_4_POST_DONE", action_fn=step_fn)])
        self.assertTrue(res.ok)
        self.assertEqual(anr_drv.anr_calls, 1)
        self.assertEqual(anr_drv.dismiss_calls, 0)  # handled at Tier 0, didn't fall through to Popup Guard

    def test_09_mumu_anr_wait_then_force_restart_and_throttle(self) -> None:
        from mumu_controller import MuMuController

        mc = MuMuController("adb", "missing_manager.exe")
        mc.anti_freeze["anr_wait_before_force_close"] = 1
        mc.anti_freeze["anr_wait_cooldown_seconds"] = 0.0
        mc.anti_freeze["anr_window_seconds"] = 60.0
        mc.anti_freeze["relaunch_cooldown_seconds"] = 0.0
        mc.anti_freeze["min_dump_interval_ms"] = 80
        cmds: list[list[str]] = []
        taps: list[tuple[int, int]] = []
        anr_state = {"still_anr": False}

        mc.dump_ui_xml = lambda serial, **kw: (  # type: ignore[method-assign]
            '<?xml version="1.0"?><hierarchy>'
            '<node resource-id="android:id/aerr_wait" text="Chờ" bounds="[100,900][300,980]" clickable="true" />'
            '<node resource-id="android:id/aerr_close" text="Đóng ứng dụng" bounds="[100,800][400,880]" clickable="true" />'
            '</hierarchy>'
        )
        mc.adb_tap = lambda serial, x, y: taps.append((x, y))  # type: ignore[method-assign]
        mc.get_current_focus = lambda serial: (  # type: ignore[method-assign]
            "mCurrentFocus=Window{u0 Application Not Responding: vbap}" if anr_state["still_anr"] else "RegisterScreen"
        )
        mc._adb = lambda args, serial=None, timeout=15, _retry=True: (cmds.append(list(args)), "")[1]  # type: ignore[method-assign]

        # 1st ANR -> taps aerr_wait and recovers cleanly
        self.assertEqual(mc.recover_from_anr(self.inst), "anr_wait_recovered")
        self.assertEqual(taps[-1], (200, 940))

        # 2nd ANR inside 60s window -> taps aerr_close, force-stops & relaunches SplashActivity
        anr_state["still_anr"] = True
        self.assertEqual(mc.recover_from_anr(self.inst), "anr_force_restarted")
        self.assertEqual(taps[-1], (250, 840))
        self.assertTrue(any("force-stop" in c for c in cmds))
        self.assertTrue(any("start" in c for c in cmds))

        # Verify dump throttle enforces spacing >= 80ms
        import time as _t

        mc._last_dump_ts[self.inst.serial] = _t.monotonic()
        t0 = _t.monotonic()
        mc._throttle_dump(self.inst.serial)
        self.assertGreaterEqual((_t.monotonic() - t0) * 1000.0, 60.0)


if __name__ == "__main__":
    unittest.main()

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


if __name__ == "__main__":
    unittest.main()

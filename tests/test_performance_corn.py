"""Unit tests for post-OTP speed tuning (`config/performance.json`) and exact 20/20 corn guarantee."""

from __future__ import annotations

import unittest
from typing import Any

from mumu_controller import MuMuInstance
from vbap_smart_macro import SmartMacroConfig, VBAPSmartMacro, compute_optimal_gift_plan, load_perf_config


class _FakeUI:
    def __init__(self, xml_seq: list[str], corn_pt: tuple[int, int] = (64, 704)):
        self._xml_seq = list(xml_seq)
        self._corn_pt = corn_pt
        self.selectors = _FakeSelectors()

    def find_element(self, serial: str, spec: Any, **kwargs: Any) -> Any:
        if spec == "corn.gift_button":
            return (object(), self._corn_pt, "Tặng bắp", False)
        if isinstance(spec, list) and spec:
            first = spec[0]
            lbl = first.get("description") or first.get("text") or "btn"
            if str(lbl).startswith("Tặng "):
                return (object(), (435, 596), str(lbl), False)
            return (object(), (450, 424), str(lbl), False)
        return None

    def safe_input_text(self, inst: Any, key: str, text: str, **kwargs: Any) -> Any:
        return type("R", (), {"ok": True, "message": "ok", "elapsed_ms": 1.0})()

    def wait_and_click(self, inst: Any, key: str, **kwargs: Any) -> Any:
        return type("R", (), {"ok": True, "message": "ok", "elapsed_ms": 1.0, "point": (764, 112)})()

    def wait_screen_ready(self, serial: str, targets: tuple[str, ...], **kwargs: Any) -> str:
        return targets[0]

    def perform_named_swipe(self, serial: str, name: str, duration_ms: int = 240) -> None:
        return None


class _FakeSelectors:
    def region(self, name: str) -> dict[str, Any]:
        if name == "corn_bar":
            return {"min_x_ratio": 0.611, "dy_ratio": 0.0281}
        return {}

    def popup_labels(self) -> tuple[str, ...]:
        return ("Đóng", "Bỏ qua")


class _FakeMuMu:
    def __init__(self, xml_seq: list[str]):
        self.ui = _FakeUI(xml_seq)
        self._xml_seq = list(xml_seq)
        self.swipes: list[int] = []
        self.taps: list[tuple[int, int]] = []
        self.focus = "mCurrentFocus=Window{u2 u0 com.halotimesgroup.vbap.app/UserProfileScreen}"

    def connect(self, inst: Any) -> str:
        return "ok"

    def get_current_focus(self, serial: str) -> str:
        return self.focus

    def get_screen_size(self, serial: str) -> tuple[int, int]:
        return (900, 1600)

    def dump_ui_xml(self, serial: str, **kwargs: Any) -> str:
        if len(self._xml_seq) > 1:
            return self._xml_seq.pop(0)
        return self._xml_seq[0]

    def adb_tap(self, serial: str, x: int, y: int) -> None:
        self.taps.append((x, y))

    def adb_swipe(self, serial: str, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 250) -> None:
        self.swipes.append(duration_ms)

    def _adb(self, args: list[str], serial: str | None = None, timeout: int = 15) -> str:
        return ""


def _post_xml(count: int, extra: str = "") -> str:
    return (
        '<?xml version="1.0"?><hierarchy>'
        '<node class="android.widget.Button" content-desc="Tặng bắp" bounds="[32,676][96,732]" clickable="true" />'
        f'<node class="android.widget.TextView" text="{count}" bounds="[780,684][828,724]" />'
        f"{extra}</hierarchy>"
    )


class TestPerformanceAndExactCorn(unittest.TestCase):
    def setUp(self) -> None:
        self.inst = MuMuInstance(index="3", name="vbap1", adb_host="127.0.0.1", adb_port=16480, is_started=True)

    def test_01_performance_json_loads_valid_bounds(self) -> None:
        perf = load_perf_config()
        self.assertTrue(0.1 <= float(perf["poll_interval"]) <= 0.4)
        self.assertGreaterEqual(float(perf["action_delay"]), 0.1)
        self.assertEqual(int(perf["target_amount"]), 20)
        self.assertGreaterEqual(int(perf["max_retries"]), 1)
        self.assertTrue(bool(perf["fast_skip_pre_balance_check"]))

    def test_02_optimal_gift_plan_never_oversends(self) -> None:
        self.assertEqual(compute_optimal_gift_plan(20), [20])
        self.assertEqual(compute_optimal_gift_plan(15), [10, 5])
        self.assertEqual(compute_optimal_gift_plan(35), [20, 10, 5])
        self.assertEqual(compute_optimal_gift_plan(20, max_affordable=10), [10])
        self.assertEqual(compute_optimal_gift_plan(0), [])

    def test_03_single_tap_20_corn_verified_by_counter(self) -> None:
        mumu = _FakeMuMu([_post_xml(120), _post_xml(140)])
        macro = VBAPSmartMacro(mumu)
        macro.perf["action_delay"] = 0.0
        macro._goto_search_screen = lambda _inst, stop_check=None: True  # type: ignore[method-assign]
        res = macro.drop_corn_on_user(self.inst, SmartMacroConfig(target_user="giahoaino1", corn_amount=20))
        self.assertIn("20/20 bắp", res)
        self.assertIn("120 → 140", res)
        # Exactly 1 long-press (700ms) + 1 gift-tier tap (search result tap is separate)
        self.assertEqual(mumu.swipes.count(int(macro.perf["long_press_duration_ms"])), 1)
        self.assertEqual(mumu.taps[-1], (435, 596))

    def test_04_partial_credit_tops_up_exact_deficit_to_20(self) -> None:
        # Initial count 120 -> first 'Tặng 20' says insufficient -> falls back to 'Tặng 10' (120->130)
        # -> ProfileScreen refresh confirms +10 arrived -> re-opens post (still 130)
        # -> loop tops up EXACT deficit 10 (130->140) -> stops at 20/20 (zero oversending!)
        mumu = _FakeMuMu(
            [
                _post_xml(120),
                _post_xml(120, '<node class="android.widget.TextView" text="Số dư không đủ" bounds="[100,500][400,560]" />'),
                _post_xml(130),
                _post_xml(130),
                _post_xml(140),
            ]
        )
        macro = VBAPSmartMacro(mumu)
        macro.perf["action_delay"] = 0.0
        macro.perf["balance_refresh_wait"] = 0.0
        macro.wait_for_corn_balance = lambda *a, **kw: 10  # type: ignore[method-assign]
        macro._goto_search_screen = lambda _inst, stop_check=None: True  # type: ignore[method-assign]
        res = macro.drop_corn_on_user(self.inst, SmartMacroConfig(target_user="giahoaino1", corn_amount=20))
        self.assertIn("20/20 bắp", res)
        self.assertIn("120 → 140", res)

    def test_05_slow_backend_reconciles_without_double_send(self) -> None:
        # Post starts at 120 -> tap 'Tặng 20' -> backend lags past the 2.2s poll loop
        # -> anti-oversend recheck sees 140 and MUST NOT tap 'Tặng 20' a second time!
        import time as _time

        class _LagMuMu(_FakeMuMu):
            def __init__(self) -> None:
                super().__init__([_post_xml(120)])
                self.dumps = 0
                self.t_first_poll: float | None = None

            def dump_ui_xml(self, serial: str, **kwargs: Any) -> str:
                self.dumps += 1
                if self.dumps == 1:
                    return _post_xml(120)
                if self.t_first_poll is None:
                    self.t_first_poll = _time.monotonic()
                if (_time.monotonic() - self.t_first_poll) >= 2.25:
                    return _post_xml(140)
                return _post_xml(120)

        mumu = _LagMuMu()
        macro = VBAPSmartMacro(mumu)
        macro.perf["action_delay"] = 0.0
        macro.perf["poll_interval"] = 0.05
        macro.perf["balance_refresh_wait"] = 0.12
        macro._goto_search_screen = lambda _inst, stop_check=None: True  # type: ignore[method-assign]
        res = macro.drop_corn_on_user(self.inst, SmartMacroConfig(target_user="giahoaino1", corn_amount=20))
        self.assertIn("20/20 bắp", res)
        self.assertIn("120 → 140", res)
        self.assertEqual(mumu.swipes.count(int(macro.perf["long_press_duration_ms"])), 1)

    def test_06_run_records_step_timings_ms(self) -> None:
        from unittest.mock import patch

        class _StubRunner:
            def __init__(self, driver: Any, config: Any = None):
                pass

            def run_steps(self, inst: Any, steps: list[Any], **kwargs: Any) -> Any:
                outputs = {s.name: s.action_fn() for s in steps}
                return type(
                    "Res",
                    (),
                    {"ok": True, "stopped": False, "outputs": outputs, "failed_step": None, "error_message": "", "error_artifacts": None},
                )()

        mumu = _FakeMuMu([_post_xml(120), _post_xml(140)])
        macro = VBAPSmartMacro(mumu)
        macro.complete_display_name_onboarding = lambda *a, **kw: "ok1"  # type: ignore[method-assign]
        macro.drop_corn_on_user = lambda *a, **kw: "ok2"  # type: ignore[method-assign]
        cfg = SmartMacroConfig(
            change_avatar=False,
            company="",
            location="",
            create_post=False,
            drop_corn=True,
            target_user="giahoaino1",
            logout_and_recreate=False,
        )
        with patch("recovery_runner.RecoveryRunner", _StubRunner):
            out = macro.run(self.inst, cfg)
        self.assertIn("ok1", out)
        self.assertIn("ok2", out)
        self.assertIn("STEP_1_DISPLAY_NAME_DONE", macro.last_timings_ms)
        self.assertIn("STEP_5_CORN_DONE", macro.last_timings_ms)


if __name__ == "__main__":
    unittest.main()

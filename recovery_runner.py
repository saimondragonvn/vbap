"""Config-driven Checkpoint persistence & 4-tier fault-tolerant State Recovery runner.

Tiers when step N fails:
- Tier 1 (Popup Guard): Dismiss blocking overlays/permission dialogs, then retry step N.
- Tier 2 (N-1 Rollback): If `detect_current_screen()` matches step N-1, re-run step N-1 then step N.
- Tier 3 (Lost-Screen Escape): Press Back up to `max_back_presses` (or relaunch app) to reach a
  known recovery screen, then resume from the nearest incomplete checkpoint.
- Tier 4 (Circuit Breaker): On exceeding `max_retries`, save PNG + XML + error JSON into
  `logs/errors/<device_id>_<step>/` and halt only this device cleanly (never crashes siblings).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from mumu_controller import MuMuInstance
    from ui_driver import UIDriver

DEFAULT_RECOVERY_CONFIG_PATH = Path(__file__).resolve().parent / "config" / "recovery.json"


def _safe_device_id(device_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(device_id or "device")).strip("_") or "device"


@dataclass(frozen=True)
class StepPolicy:
    max_retries: int = 3
    step_timeout_seconds: float = 25.0
    sensitive: bool = False


@dataclass(frozen=True)
class RecoveryConfig:
    max_retries: int = 3
    step_timeout_seconds: float = 25.0
    max_back_presses: int = 4
    popup_retry_delay_seconds: float = 0.35
    step_retry_delay_seconds: float = 0.4
    relaunch_on_lost: bool = True
    anr_recovery_enabled: bool = True
    checkpoint_dir: str = "data/checkpoints"
    error_log_dir: str = "logs/errors"
    recovery_home_screens: tuple[str, ...] = ("NEWSFEED", "PROFILE", "REGISTER")
    checkpoints: tuple[str, ...] = ()
    step_policies: dict[str, StepPolicy] = field(default_factory=dict)

    def policy_for(self, step_name: str, override_max_retries: int | None = None, override_sensitive: bool | None = None) -> StepPolicy:
        base = self.step_policies.get(step_name)
        max_r = base.max_retries if base else self.max_retries
        timeout_s = base.step_timeout_seconds if base else self.step_timeout_seconds
        sensitive = base.sensitive if base else False
        if override_max_retries is not None:
            max_r = max(1, int(override_max_retries))
        if override_sensitive is not None:
            sensitive = bool(override_sensitive)
        return StepPolicy(max_retries=max(1, max_r), step_timeout_seconds=timeout_s, sensitive=sensitive)

    @classmethod
    def load(cls, path: str | Path = DEFAULT_RECOVERY_CONFIG_PATH) -> RecoveryConfig:
        cfg_path = Path(path)
        if not cfg_path.exists():
            return cls()
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        defaults = raw.get("defaults") or {}
        policies: dict[str, StepPolicy] = {}
        for name, item in (raw.get("step_policies") or {}).items():
            if isinstance(item, dict):
                policies[str(name)] = StepPolicy(
                    max_retries=max(1, int(item.get("max_retries", defaults.get("max_retries", 3)))),
                    step_timeout_seconds=max(1.0, float(item.get("step_timeout_seconds", defaults.get("step_timeout_seconds", 25.0)))),
                    sensitive=bool(item.get("sensitive", False)),
                )
        homes = tuple(str(s) for s in (raw.get("recovery_home_screens") or ("NEWSFEED", "PROFILE", "REGISTER")))
        cps = tuple(str(c) for c in (raw.get("checkpoints") or ()))
        anti_freeze = raw.get("anti_freeze") or {}
        return cls(
            max_retries=max(1, int(defaults.get("max_retries", 3))),
            step_timeout_seconds=max(1.0, float(defaults.get("step_timeout_seconds", 25.0))),
            max_back_presses=max(1, int(defaults.get("max_back_presses", 4))),
            popup_retry_delay_seconds=max(0.0, float(defaults.get("popup_retry_delay_seconds", 0.35))),
            step_retry_delay_seconds=max(0.0, float(defaults.get("step_retry_delay_seconds", 0.4))),
            relaunch_on_lost=bool(defaults.get("relaunch_on_lost", True)),
            anr_recovery_enabled=bool(anti_freeze.get("anr_recovery_enabled", True)),
            checkpoint_dir=str(defaults.get("checkpoint_dir", "data/checkpoints")),
            error_log_dir=str(defaults.get("error_log_dir", "logs/errors")),
            recovery_home_screens=homes,
            checkpoints=cps,
            step_policies=policies,
        )


class CheckpointStore:
    """Thread-safe atomic JSON checkpoint store scoped per device."""

    def __init__(self, checkpoint_dir: str | Path = "data/checkpoints"):
        self.checkpoint_dir = Path(checkpoint_dir)
        self._lock = threading.Lock()

    def _path_for(self, device_id: str) -> Path:
        return self.checkpoint_dir / f"{_safe_device_id(device_id)}.json"

    def load(self, device_id: str) -> dict[str, Any]:
        with self._lock:
            p = self._path_for(device_id)
            if not p.exists():
                return {"device_id": device_id, "completed": {}, "updated_at": None}
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("completed"), dict):
                    return raw
            except (OSError, json.JSONDecodeError):
                pass
            return {"device_id": device_id, "completed": {}, "updated_at": None}

    def _save_unlocked(self, device_id: str, data: dict[str, Any]) -> None:
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
        p = self._path_for(device_id)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)

    def is_done(self, device_id: str, checkpoint_name: str) -> bool:
        data = self.load(device_id)
        return checkpoint_name in (data.get("completed") or {})

    def mark_done(self, device_id: str, checkpoint_name: str, detail: str = "") -> None:
        with self._lock:
            p = self._path_for(device_id)
            if p.exists():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if not isinstance(data, dict) or not isinstance(data.get("completed"), dict):
                        data = {"device_id": device_id, "completed": {}}
                except (OSError, json.JSONDecodeError):
                    data = {"device_id": device_id, "completed": {}}
            else:
                data = {"device_id": device_id, "completed": {}}
            now = datetime.now(timezone.utc).isoformat()
            data["device_id"] = device_id
            data["updated_at"] = now
            data["completed"][checkpoint_name] = {"at": now, "detail": str(detail)}
            self._save_unlocked(device_id, data)

    def reset(self, device_id: str) -> None:
        with self._lock:
            p = self._path_for(device_id)
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass


@dataclass(frozen=True)
class StepSpec:
    """Declarative step executed under Checkpoint persistence and 4-tier Recovery."""

    name: str
    action_fn: Callable[[], str | None]
    expected_screens: tuple[str, ...] = ()
    prev_screens: tuple[str, ...] = ()
    prev_step_name: str | None = None
    is_done_check: Callable[[], bool] | None = None
    sensitive: bool | None = None
    max_retries: int | None = None


@dataclass(frozen=True)
class DeviceRunResult:
    device_id: str
    ok: bool
    stopped: bool = False
    completed_steps: tuple[str, ...] = ()
    skipped_checkpoints: tuple[str, ...] = ()
    failed_step: str | None = None
    error_message: str = ""
    recovery_events: tuple[str, ...] = ()
    error_artifacts: dict[str, str] | None = None
    outputs: dict[str, str] = field(default_factory=dict)


class RecoveryRunner:
    """Executes ordered Checkpoint steps with 4-tier fault recovery and Idempotency guards."""

    def __init__(
        self,
        driver: UIDriver,
        config: RecoveryConfig | None = None,
        checkpoint_store: CheckpointStore | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        self.driver = driver
        self.config = config or RecoveryConfig.load()
        self.checkpoints = checkpoint_store or CheckpointStore(self.config.checkpoint_dir)
        self._sleep_fn = sleep_fn

    def _safe_is_done(self, step: StepSpec) -> bool:
        if step.is_done_check is None:
            return False
        try:
            return bool(step.is_done_check())
        except Exception:
            return False

    def _escape_lost_screen(
        self,
        instance: MuMuInstance,
        home_screens: tuple[str, ...],
        emit: Callable[[str], None],
    ) -> str:
        serial = instance.serial
        for back_idx in range(1, self.config.max_back_presses + 1):
            if self.config.anr_recovery_enabled:
                anr_res = self._try_recover_anr(instance)
                if anr_res:
                    emit(f"Tầng 0 (ANR trong lúc thoát màn): {anr_res}")
                    return self.driver.detect_current_screen(serial)
            self.driver.press_back_ui(serial)
            self._sleep_fn(min(0.45, self.config.step_retry_delay_seconds))
            screen = self.driver.detect_current_screen(serial)
            emit(f"Tầng 3: Back {back_idx}/{self.config.max_back_presses} -> {screen}")
            if screen in home_screens:
                return screen
        if self.config.relaunch_on_lost:
            emit("Tầng 3: Vẫn lạc màn hình -> khởi động lại app (SplashActivity)")
            self.driver.relaunch_app(instance)
            self._sleep_fn(max(0.6, self.config.step_retry_delay_seconds))
            return self.driver.detect_current_screen(serial)
        return self.driver.detect_current_screen(serial)

    def _try_recover_anr(self, instance: MuMuInstance) -> str | None:
        handler = getattr(self.driver, "handle_anr_if_present", None)
        if not callable(handler):
            return None
        try:
            return handler(instance)
        except Exception:
            return None

    def run_steps(
        self,
        instance: MuMuInstance,
        steps: list[StepSpec],
        *,
        device_id: str | None = None,
        resume: bool = True,
        reset_on_success: bool = False,
        stop_check: Callable[[], bool] | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> DeviceRunResult:
        dev_id = device_id or instance.name
        serial = instance.serial
        step_map = {s.name: s for s in steps}
        completed: list[str] = []
        skipped: list[str] = []
        events: list[str] = []
        outputs: dict[str, str] = {}

        def emit(msg: str) -> None:
            events.append(msg)
            if on_log:
                on_log(f"[{dev_id}] {msg}")

        for step in steps:
            if stop_check and stop_check():
                return DeviceRunResult(
                    device_id=dev_id,
                    ok=False,
                    stopped=True,
                    completed_steps=tuple(completed),
                    skipped_checkpoints=tuple(skipped),
                    recovery_events=tuple(events),
                    outputs=outputs,
                )

            if resume and self.checkpoints.is_done(dev_id, step.name):
                skipped.append(step.name)
                completed.append(step.name)
                emit(f"Bỏ qua checkpoint đã xong: {step.name}")
                continue

            policy = self.config.policy_for(
                step.name,
                override_max_retries=step.max_retries,
                override_sensitive=step.sensitive,
            )

            # Pre-run Idempotency check (avoids re-running completed sensitive/normal steps)
            if self._safe_is_done(step):
                self.checkpoints.mark_done(dev_id, step.name, detail="idempotency_precheck")
                skipped.append(step.name)
                completed.append(step.name)
                emit(f"Idempotency: {step.name} đã hoàn tất sẵn trên màn hình -> đánh dấu DONE")
                continue

            last_exc: Exception | None = None
            step_succeeded = False

            for attempt in range(1, policy.max_retries + 1):
                if stop_check and stop_check():
                    return DeviceRunResult(
                        device_id=dev_id,
                        ok=False,
                        stopped=True,
                        completed_steps=tuple(completed),
                        skipped_checkpoints=tuple(skipped),
                        recovery_events=tuple(events),
                        outputs=outputs,
                    )

                # On retries of sensitive steps, ALWAYS re-check completion to prevent duplicate actions!
                if attempt > 1 and (policy.sensitive or step.is_done_check is not None):
                    if self._safe_is_done(step):
                        self.checkpoints.mark_done(dev_id, step.name, detail=f"idempotency_retry_{attempt}")
                        outputs[step.name] = "Đã xác nhận hoàn tất (tránh bấm lặp)"
                        completed.append(step.name)
                        emit(f"Idempotency (retry {attempt}): {step.name} đã thành công ở lần trước -> không bấm lặp")
                        step_succeeded = True
                        break

                try:
                    raw_out = step.action_fn()
                    out_txt = str(raw_out) if raw_out is not None else "OK"
                    self.checkpoints.mark_done(dev_id, step.name, detail=out_txt)
                    outputs[step.name] = out_txt
                    completed.append(step.name)
                    step_succeeded = True
                    break
                except Exception as exc:
                    last_exc = exc
                    if getattr(exc, "block_recovery_and_logout", False):
                        emit(f"[BLOCK_LOGOUT] Ngắt ngay luồng tại {step.name}: {exc}")
                        return DeviceRunResult(
                            device_id=dev_id,
                            ok=False,
                            stopped=False,
                            completed_steps=tuple(completed),
                            skipped_checkpoints=tuple(skipped),
                            failed_step=step.name,
                            error_message=str(exc),
                            recovery_events=tuple(events),
                            error_artifacts=getattr(exc, "artifacts", None),
                            outputs=outputs,
                        )
                    emit(f"Lỗi bước {step.name} (lần {attempt}/{policy.max_retries}): {exc}")

                    if attempt >= policy.max_retries:
                        break

                    # If sensitive step already took effect right before timeout/error, accept without retry!
                    if policy.sensitive and self._safe_is_done(step):
                        self.checkpoints.mark_done(dev_id, step.name, detail="idempotency_post_error")
                        outputs[step.name] = "Đã xác nhận hoàn tất sau timeout (chống trùng)"
                        completed.append(step.name)
                        emit(f"Idempotency sau lỗi: {step.name} đã hoàn tất -> đánh dấu DONE, không lặp lại")
                        step_succeeded = True
                        break

                    # Compute screen ONCE per recovery cycle (avoids redundant XML dumps on a lagging phone)
                    cur_screen = self.driver.detect_current_screen(serial)

                    # Tier 0: ANR Guard ("Ứng dụng không phản hồi" -> Wait once, then Force-Stop + Relaunch)
                    if self.config.anr_recovery_enabled:
                        low_err = str(exc).lower()
                        anr_hint = any(h in low_err for h in ("anr", "không phản hồi", "not responding", "timeout"))
                        anr_action = self._try_recover_anr(instance) if (anr_hint or cur_screen == "APP_NOT_RESPONDING") else None
                        if anr_action:
                            emit(f"Tầng 0 (ANR Guard): {anr_action} -> thử lại {step.name}")
                            self._sleep_fn(self.config.step_retry_delay_seconds)
                            continue

                    # Tier 1: Popup Guard
                    dismissed = self.driver.dismiss_blocking_popups(serial, max_attempts=2)
                    if dismissed:
                        emit(f"Tầng 1 (Popup Guard): Đã đóng {dismissed} -> thử lại {step.name}")
                        self._sleep_fn(self.config.popup_retry_delay_seconds)
                        continue

                    # Tier 2: Roll back to step N-1 when lag swallowed the transition click
                    if step.prev_screens and cur_screen in step.prev_screens:
                        prev_spec = step_map.get(step.prev_step_name) if step.prev_step_name else None
                        if prev_spec is not None:
                            emit(f"Tầng 2 (Lag N-1): Đang kẹt ở {cur_screen} -> chạy lại {prev_spec.name} rồi sang {step.name}")
                            try:
                                prev_spec.action_fn()
                                self.checkpoints.mark_done(dev_id, prev_spec.name, detail="tier2_rollback")
                            except Exception as prev_exc:
                                emit(f"Tầng 2 cảnh báo khi chạy lại {prev_spec.name}: {prev_exc}")
                        else:
                            emit(f"Tầng 2 (Lag N-1): Đang ở màn trước {cur_screen} -> thử lại {step.name}")
                        self._sleep_fn(self.config.step_retry_delay_seconds)
                        continue

                    # Tier 3: Lost screen -> Back (<= max_back_presses) or Relaunch app -> continue at nearest checkpoint
                    if step.expected_screens and cur_screen not in step.expected_screens:
                        emit(f"Tầng 3 (Lạc màn hình {cur_screen}, kỳ vọng {step.expected_screens}) -> thoát về màn chính")
                        self._escape_lost_screen(instance, self.config.recovery_home_screens, emit)
                        self._sleep_fn(self.config.step_retry_delay_seconds)
                        continue

                    self._sleep_fn(self.config.step_retry_delay_seconds)

            if not step_succeeded:
                # Tier 4: Circuit Breaker — capture PNG + XML + JSON into logs/errors/<device_id>_<step>/ and halt ONLY this device
                err_msg = str(last_exc) if last_exc is not None else "Step failed"
                artifacts = self.driver.save_step_error_artifacts(
                    serial,
                    dev_id,
                    step.name,
                    error_message=err_msg,
                    error_log_dir=self.config.error_log_dir,
                )
                emit(f"Tầng 4 (Circuit Breaker): Dừng riêng {dev_id} tại {step.name} | Artifacts: {artifacts.get('dir')}")
                return DeviceRunResult(
                    device_id=dev_id,
                    ok=False,
                    stopped=False,
                    completed_steps=tuple(completed),
                    skipped_checkpoints=tuple(skipped),
                    failed_step=step.name,
                    error_message=err_msg,
                    recovery_events=tuple(events),
                    error_artifacts=artifacts,
                    outputs=outputs,
                )

        if reset_on_success:
            self.checkpoints.reset(dev_id)

        return DeviceRunResult(
            device_id=dev_id,
            ok=True,
            stopped=False,
            completed_steps=tuple(completed),
            skipped_checkpoints=tuple(skipped),
            recovery_events=tuple(events),
            outputs=outputs,
        )

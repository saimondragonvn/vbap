"""Unified selector-first, window-independent UI Action Layer for MuMu/ADB automation.

Design goals for 8GB RAM hosts:
- Send all input strictly through Android-internal uiautomator2 JSON-RPC / ADB (immune to Windows resize/minimize).
- Resolve selectors from `config/selectors.json` (resourceId -> description -> text -> xpath).
- Use relative ratios `(x_ratio, y_ratio)` multiplied by live `wm size` only as fallback (zero hardcoded 900x1600 pixels).
- Avoid continuous screenshot polling; capture PNG + XML artifacts into `logs/errors/` ONLY on failure.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from mumu_controller import MuMuController, MuMuInstance

DEFAULT_SELECTORS_PATH = Path(__file__).resolve().parent.parent / "config" / "selectors.json"
DEFAULT_ERROR_LOG_DIR = Path(__file__).resolve().parent.parent / "logs" / "errors"


@dataclass(frozen=True)
class ActionResult:
    ok: bool
    method: str  # "u2_selector" | "u2_xpath" | "ratio_fallback" | "intent" | "failed"
    selector_key: str
    label: str = ""
    point: tuple[int, int] | None = None
    elapsed_ms: float = 0.0
    error_artifacts: dict[str, str] | None = None
    message: str = ""


class SelectorStore:
    """Loads UI selectors, public Intents, region ratios, and overlay probes from JSON."""

    def __init__(self, path: str | Path = DEFAULT_SELECTORS_PATH):
        self.path = Path(path)
        self._data: dict[str, Any] = {}
        self.reload()

    def reload(self) -> None:
        if not self.path.exists():
            raise FileNotFoundError(f"Không tìm thấy file selector: {self.path}")
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Cấu trúc JSON selector không hợp lệ: {self.path}")
        self._data = raw

    def app_info(self) -> dict[str, str]:
        return dict(self._data.get("app") or {})

    def popup_labels(self) -> tuple[str, ...]:
        items = self._data.get("popup_dismiss_labels") or ()
        return tuple(str(x) for x in items if str(x).strip())

    def element(self, key: str) -> dict[str, Any]:
        entry = (self._data.get("elements") or {}).get(key)
        return dict(entry) if isinstance(entry, dict) else {}

    def selectors_for(self, key: str) -> list[dict[str, Any]]:
        entry = self.element(key)
        sels = entry.get("selectors")
        return [dict(s) for s in sels if isinstance(s, dict)] if isinstance(sels, list) else []

    def fallback_ratio(self, key: str) -> tuple[float, float] | None:
        ratio = self.element(key).get("fallback_ratio")
        if isinstance(ratio, (list, tuple)) and len(ratio) == 2:
            return float(ratio[0]), float(ratio[1])
        return None

    def placeholder_hints(self, key: str) -> tuple[str, ...]:
        hints = self.element(key).get("placeholder_hints") or ()
        return tuple(str(h).strip().lower() for h in hints if str(h).strip())

    def screen_intent(self, screen_key: str) -> dict[str, Any] | None:
        entry = (self._data.get("screens") or {}).get(screen_key)
        return dict(entry) if isinstance(entry, dict) else None

    def region(self, name: str) -> dict[str, Any]:
        entry = (self._data.get("regions") or {}).get(name)
        return dict(entry) if isinstance(entry, dict) else {}

    def swipe_ratio(self, name: str) -> tuple[float, float, float, float]:
        coords = (self.region("swipes")).get(name)
        if not (isinstance(coords, (list, tuple)) and len(coords) == 4):
            raise KeyError(f"Thiếu cấu hình swipe ratio '{name}' trong {self.path}")
        return float(coords[0]), float(coords[1]), float(coords[2]), float(coords[3])

    def overlay_probe(self, name: str) -> dict[str, Any] | None:
        entry = (self._data.get("overlay_probes") or {}).get(name)
        return dict(entry) if isinstance(entry, dict) else None


def _bounds_to_rect(bounds: Any) -> tuple[int, int, int, int] | None:
    if isinstance(bounds, dict):
        x1 = int(bounds.get("left", 0))
        y1 = int(bounds.get("top", 0))
        x2 = int(bounds.get("right", 0))
        y2 = int(bounds.get("bottom", 0))
        return (x1, y1, x2, y2) if x2 > x1 and y2 > y1 else None
    if isinstance(bounds, str):
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds)
        if m:
            x1, y1, x2, y2 = map(int, m.groups())
            return (x1, y1, x2, y2) if x2 > x1 and y2 > y1 else None
    return None


def _rect_center(rect: tuple[int, int, int, int]) -> tuple[int, int]:
    return (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2


def _safe_tag(tag: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "_", tag or "ui_error").strip("_")[:60] or "ui_error"


class UIActions:
    """Standardized ADB / uiautomator2 UI action wrappers independent of PC window size."""

    def __init__(
        self,
        mumu: MuMuController,
        selectors_path: str | Path = DEFAULT_SELECTORS_PATH,
        error_log_dir: str | Path = DEFAULT_ERROR_LOG_DIR,
    ):
        self.mumu = mumu
        self.selectors = SelectorStore(selectors_path)
        self.error_log_dir = Path(error_log_dir)

    def screen_size(self, serial: str) -> tuple[int, int]:
        """Return live internal Android `(width, height)` via u2 or `wm size` (no hardcoded default)."""
        return self.mumu.get_screen_size(serial)

    def ratio_to_point(self, serial: str, x_ratio: float, y_ratio: float) -> tuple[int, int]:
        w, h = self.screen_size(serial)
        px = max(0, min(w - 1, int(round(w * float(x_ratio)))))
        py = max(0, min(h - 1, int(round(h * float(y_ratio)))))
        return px, py

    def tap_ratio(self, serial: str, x_ratio: float, y_ratio: float) -> tuple[int, int]:
        pt = self.ratio_to_point(serial, x_ratio, y_ratio)
        self.mumu.adb_tap(serial, pt[0], pt[1])
        return pt

    def swipe_ratio(
        self,
        serial: str,
        x1_r: float,
        y1_r: float,
        x2_r: float,
        y2_r: float,
        duration_ms: int = 250,
    ) -> None:
        w, h = self.screen_size(serial)
        x1 = max(0, min(w - 1, int(round(w * float(x1_r)))))
        y1 = max(0, min(h - 1, int(round(h * float(y1_r)))))
        x2 = max(0, min(w - 1, int(round(w * float(x2_r)))))
        y2 = max(0, min(h - 1, int(round(h * float(y2_r)))))
        self.mumu.adb_swipe(serial, x1, y1, x2, y2, duration_ms=duration_ms)

    def perform_named_swipe(self, serial: str, swipe_name: str, duration_ms: int = 260) -> None:
        x1_r, y1_r, x2_r, y2_r = self.selectors.swipe_ratio(swipe_name)
        self.swipe_ratio(serial, x1_r, y1_r, x2_r, y2_r, duration_ms=duration_ms)

    def _resolve_spec(
        self,
        selector_key_or_spec: str | dict[str, Any] | list[dict[str, Any]],
    ) -> tuple[str, list[dict[str, Any]], tuple[float, float] | None, float, float]:
        if isinstance(selector_key_or_spec, str):
            entry = self.selectors.element(selector_key_or_spec)
            specs = self.selectors.selectors_for(selector_key_or_spec)
            fallback = self.selectors.fallback_ratio(selector_key_or_spec)
            min_y_r = float(entry.get("min_y_ratio", 0.0))
            max_y_r = float(entry.get("max_y_ratio", 1.0))
            return selector_key_or_spec, specs, fallback, min_y_r, max_y_r
        if isinstance(selector_key_or_spec, dict):
            return "inline_selector", [selector_key_or_spec], None, 0.0, 1.0
        return "inline_list", list(selector_key_or_spec), None, 0.0, 1.0

    def _build_u2_obj(self, dev: Any, spec: dict[str, Any]) -> tuple[Any, bool]:
        if "xpath" in spec:
            return dev.xpath(str(spec["xpath"])), True
        allowed = (
            "resourceId",
            "resourceIdMatches",
            "text",
            "textContains",
            "textMatches",
            "description",
            "descriptionContains",
            "descriptionMatches",
            "className",
            "clickable",
            "enabled",
            "focused",
        )
        kwargs = {k: spec[k] for k in allowed if k in spec}
        return dev(**kwargs), False

    def _match_once_u2(
        self,
        serial: str,
        specs: list[dict[str, Any]],
        *,
        min_y_ratio: float = 0.0,
        max_y_ratio: float = 1.0,
        require_clickable: bool = False,
        prefer_bottom: bool = False,
    ) -> tuple[Any, tuple[int, int], str, bool] | None:
        dev = self.mumu.get_u2_device(serial)
        if dev is None:
            return None
        w, h = self.screen_size(serial)
        min_y = int(round(h * min_y_ratio))
        max_y = int(round(h * max_y_ratio))

        for spec in specs:
            try:
                with self.mumu._get_serial_lock(serial):
                    obj, is_xpath = self._build_u2_obj(dev, spec)
                    if not obj.exists:
                        continue
                    if is_xpath:
                        elems = obj.all()
                        candidates: list[tuple[Any, tuple[int, int], str]] = []
                        for el in elems:
                            info = el.info or {}
                            if require_clickable and not info.get("clickable", False):
                                continue
                            if "enabled" in spec and bool(info.get("enabled", True)) != bool(spec["enabled"]):
                                continue
                            rect = _bounds_to_rect(info.get("bounds"))
                            if not rect:
                                continue
                            cx, cy = _rect_center(rect)
                            if min_y <= cy <= max_y:
                                lbl = str(info.get("text") or info.get("contentDescription") or info.get("resourceName") or "xpath")
                                candidates.append((el, (cx, cy), lbl))
                        if candidates:
                            candidates.sort(key=lambda it: it[1][1], reverse=prefer_bottom)
                            el, pt, lbl = candidates[0]
                            return el, pt, lbl, True
                        continue

                    count = obj.count
                    if count <= 0:
                        continue
                    candidates = []
                    for idx in range(min(count, 10)):
                        inst_obj = obj[idx] if count > 1 else obj
                        info = inst_obj.info or {}
                        if require_clickable and not info.get("clickable", False):
                            continue
                        if "enabled" in spec and bool(info.get("enabled", True)) != bool(spec["enabled"]):
                            continue
                        rect = _bounds_to_rect(info.get("bounds"))
                        if not rect:
                            continue
                        cx, cy = _rect_center(rect)
                        if min_y <= cy <= max_y:
                            lbl = str(
                                info.get("text")
                                or info.get("contentDescription")
                                or info.get("resourceName")
                                or spec.get("resourceId")
                                or spec.get("text")
                                or spec.get("description")
                                or "element"
                            )
                            candidates.append((inst_obj, (cx, cy), lbl))
                    if candidates:
                        candidates.sort(key=lambda it: it[1][1], reverse=prefer_bottom)
                        el, pt, lbl = candidates[0]
                        return el, pt, lbl, False
            except Exception:
                self.mumu._drop_u2_device(serial)
                return None
        return None

    def find_element(
        self,
        serial: str,
        selector_key_or_spec: str | dict[str, Any] | list[dict[str, Any]],
        *,
        timeout: float = 0.0,
        poll_interval: float = 0.2,
        min_y_ratio: float | None = None,
        max_y_ratio: float | None = None,
        require_clickable: bool = False,
        prefer_bottom: bool = False,
        stop_check: Callable[[], bool] | None = None,
    ) -> tuple[Any, tuple[int, int], str, bool] | None:
        """Smart selector lookup using persistent u2 (`exists` polling, no full XML dump storm)."""
        _key, specs, _fb, cfg_min_y, cfg_max_y = self._resolve_spec(selector_key_or_spec)
        lo_y = cfg_min_y if min_y_ratio is None else float(min_y_ratio)
        hi_y = cfg_max_y if max_y_ratio is None else float(max_y_ratio)
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            if stop_check and stop_check():
                return None
            hit = self._match_once_u2(
                serial,
                specs,
                min_y_ratio=lo_y,
                max_y_ratio=hi_y,
                require_clickable=require_clickable,
                prefer_bottom=prefer_bottom,
            )
            if hit is not None:
                return hit
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(poll_interval, remaining))

    def wait_gone(
        self,
        serial: str,
        selector_key_or_spec: str | dict[str, Any] | list[dict[str, Any]],
        *,
        timeout: float = 5.0,
        poll_interval: float = 0.2,
        stop_check: Callable[[], bool] | None = None,
    ) -> bool:
        """Return True once the target selector disappears from screen."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            if stop_check and stop_check():
                return False
            if self.find_element(serial, selector_key_or_spec, timeout=0.0) is None:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(poll_interval, remaining))

    def capture_error_artifacts(self, serial: str, tag: str = "ui_error") -> dict[str, str]:
        """Save UI XML dump and PNG screenshot into `logs/errors/` strictly on failure."""
        self.error_log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:-3]
        base = self.error_log_dir / f"{stamp}_{_safe_tag(tag)}"
        saved: dict[str, str] = {}

        # 1. XML hierarchy dump
        try:
            xml_text = self.mumu.dump_ui_xml(serial, timeout=6, retries=1, compressed=False)
            xml_path = base.with_suffix(".xml")
            xml_path.write_text(xml_text, encoding="utf-8")
            saved["xml"] = str(xml_path)
        except Exception:
            pass

        # 2. Single-shot PNG screenshot (freed immediately after writing to disk)
        png_path = base.with_suffix(".png")
        try:
            dev = self.mumu.get_u2_device(serial)
            if dev is not None:
                with self.mumu._get_serial_lock(serial):
                    img = dev.screenshot()
                if img is not None:
                    img.save(str(png_path))
                    img.close()
                    saved["png"] = str(png_path)
                    return saved
        except Exception:
            pass

        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                [self.mumu.adb_path, "-s", serial, "exec-out", "screencap", "-p"],
                capture_output=True,
                timeout=8,
                creationflags=creationflags,
            )
            if proc.returncode == 0 and proc.stdout.startswith(b"\x89PNG"):
                png_path.write_bytes(proc.stdout)
                saved["png"] = str(png_path)
        except Exception:
            pass
        return saved

    def click_element(
        self,
        instance: MuMuInstance,
        selector_key_or_spec: str | dict[str, Any] | list[dict[str, Any]],
        *,
        timeout: float = 2.0,
        retries: int = 2,
        allow_ratio_fallback: bool = True,
        min_y_ratio: float | None = None,
        max_y_ratio: float | None = None,
        require_clickable: bool = False,
        prefer_bottom: bool = False,
        capture_on_error: bool = True,
        stop_check: Callable[[], bool] | None = None,
    ) -> ActionResult:
        """Click an element by selector (priority: resourceId -> description -> text -> xpath)."""
        t0 = time.perf_counter()
        self.mumu.connect(instance)
        serial = instance.serial
        key, _specs, fallback_ratio, _cfg_min_y, _cfg_max_y = self._resolve_spec(selector_key_or_spec)

        for attempt in range(max(1, int(retries))):
            if stop_check and stop_check():
                return ActionResult(ok=False, method="failed", selector_key=key, message="Đã dừng")
            hit = self.find_element(
                serial,
                selector_key_or_spec,
                timeout=timeout if attempt == 0 else min(1.0, timeout),
                min_y_ratio=min_y_ratio,
                max_y_ratio=max_y_ratio,
                require_clickable=require_clickable,
                prefer_bottom=prefer_bottom,
                stop_check=stop_check,
            )
            if hit is not None:
                _el, pt, lbl, is_xpath = hit
                # Click live selector bounds center directly via persistent u2 JSON-RPC `dev.click(x, y)`
                # (avoids u2 UiObject.click() stalling ~10s waiting for idle on animated React Native screens).
                self.mumu.adb_tap(serial, pt[0], pt[1])
                return ActionResult(
                    ok=True,
                    method="u2_xpath" if is_xpath else "u2_selector",
                    selector_key=key,
                    label=lbl,
                    point=pt,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    message=f"Đã bấm [{lbl}] qua selector '{key}' tại {pt}",
                )
            if attempt + 1 < retries:
                time.sleep(0.15)

        # Fallback: normalized ratio multiplied by live wm size (ONLY when explicitly configured)
        if allow_ratio_fallback and fallback_ratio is not None:
            pt = self.tap_ratio(serial, fallback_ratio[0], fallback_ratio[1])
            return ActionResult(
                ok=True,
                method="ratio_fallback",
                selector_key=key,
                label=key,
                point=pt,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                message=f"Fallback tỷ lệ ({fallback_ratio[0]:.4f}, {fallback_ratio[1]:.4f}) -> {pt}",
            )

        artifacts = self.capture_error_artifacts(serial, f"click_{key}") if capture_on_error else None
        return ActionResult(
            ok=False,
            method="failed",
            selector_key=key,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            error_artifacts=artifacts,
            message=f"Không tìm thấy phần tử '{key}'",
        )

    def wait_and_click(
        self,
        instance: MuMuInstance,
        selector_key_or_spec: str | dict[str, Any] | list[dict[str, Any]],
        *,
        timeout: float = 8.0,
        retries: int = 2,
        **kwargs: Any,
    ) -> ActionResult:
        """Wait until element exists (smart polling, no blind sleep) then click it."""
        return self.click_element(
            instance,
            selector_key_or_spec,
            timeout=timeout,
            retries=retries,
            **kwargs,
        )

    def safe_input_text(
        self,
        instance: MuMuInstance,
        selector_key_or_spec: str | dict[str, Any] | list[dict[str, Any]],
        text: str,
        **kwargs: Any,
    ) -> ActionResult:
        """Alias of `input_text_safe` matching standard automation naming."""
        return self.input_text_safe(instance, selector_key_or_spec, text, **kwargs)

    def wait_screen_ready(
        self,
        serial: str,
        activities: str | tuple[str, ...],
        *,
        timeout: float = 10.0,
        poll_interval: float = 0.2,
        stop_check: Callable[[], bool] | None = None,
    ) -> str:
        """Poll current Android Activity name via persistent u2 until one of `activities` is focused."""
        targets = (activities,) if isinstance(activities, str) else tuple(activities)
        deadline = time.monotonic() + max(0.2, float(timeout))
        last_act = ""
        while True:
            if stop_check and stop_check():
                return last_act
            focus = self.mumu.get_current_focus(serial)
            if focus and "/" in focus:
                last_act = focus.split("/")[-1].strip().rstrip("}").split()[-1].split(".")[-1]
            if last_act in targets:
                return last_act
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return last_act
            time.sleep(min(poll_interval, remaining))

    def input_text_safe(
        self,
        instance: MuMuInstance,
        selector_key_or_spec: str | dict[str, Any] | list[dict[str, Any]],
        text: str,
        *,
        input_mode: str = "auto",  # "auto" | "digits" | "unicode" | "ascii"
        clear_first: bool = True,
        timeout: float = 4.0,
        allow_ratio_fallback: bool = True,
        hide_keyboard: bool = False,
        capture_on_error: bool = True,
    ) -> ActionResult:
        """Focus element via selector (or configured ratio fallback) and inject text safely."""
        t0 = time.perf_counter()
        self.mumu.connect(instance)
        serial = instance.serial
        key, _specs, fallback_ratio, _lo, _hi = self._resolve_spec(selector_key_or_spec)
        placeholder_hints = self.selectors.placeholder_hints(key) if isinstance(selector_key_or_spec, str) else ()

        hit = self.find_element(serial, selector_key_or_spec, timeout=timeout)
        pt: tuple[int, int] | None = None
        label = key
        method = "u2_selector"
        el = None

        if hit is not None:
            el, pt, label, is_xpath = hit
            method = "u2_xpath" if is_xpath else "u2_selector"
            current_txt = ""
            try:
                current_txt = str((el.info or {}).get("text") or "").strip()
            except Exception:
                current_txt = ""
            if clear_first and current_txt.lower() in placeholder_hints:
                clear_first = False
            # Skip redundant typing when field already holds the exact target string
            if current_txt == text and (text != "" or not placeholder_hints):
                if hide_keyboard:
                    self.mumu.hide_keyboard_if_shown(serial)
                return ActionResult(
                    ok=True,
                    method=method,
                    selector_key=key,
                    label=label,
                    point=pt,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    message=f"Ô [{label}] đã có sẵn giá trị mục tiêu",
                )
            # Tap live bounds center directly via JSON-RPC `dev.click(x, y)` (avoids 20s RN UiObject.set_text stall!)
            self.mumu.adb_tap(serial, pt[0], pt[1])
        elif allow_ratio_fallback and fallback_ratio is not None:
            pt = self.tap_ratio(serial, fallback_ratio[0], fallback_ratio[1])
            method = "ratio_fallback"
        else:
            artifacts = self.capture_error_artifacts(serial, f"input_{key}") if capture_on_error else None
            return ActionResult(
                ok=False,
                method="failed",
                selector_key=key,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                error_artifacts=artifacts,
                message=f"Không tìm thấy ô nhập '{key}'",
            )

        clear_cmd = "input keyevent 123; input keyevent --longpress 67 67 67 67 67 67 67 67 67 67 67 67; " if clear_first else ""
        if input_mode == "digits" or (input_mode == "auto" and key == "otp.input" and re.fullmatch(r"\d{4,8}", text.strip())):
            keycodes = " ".join(str(7 + int(d)) for d in text.strip())
            self.mumu._adb(["shell", f"sleep 0.16; input keyevent {keycodes}"], serial=serial)
        elif input_mode == "unicode" or (input_mode == "auto" and (not text.isascii() or "\n" in text)):
            time.sleep(0.16)
            if clear_first:
                self.mumu.clear_focused_input(serial)
            self.mumu.input_unicode_text(instance, text)
        elif text == "":
            if clear_first:
                self.mumu._adb(["shell", f"sleep 0.12; {clear_cmd.rstrip('; ')}"], serial=serial)
        else:
            safe_txt = self.mumu._escape_adb_text(text)
            self.mumu._adb(["shell", f"sleep 0.16; {clear_cmd}input text {safe_txt}"], serial=serial)

        if hide_keyboard:
            self.mumu.hide_keyboard_if_shown(serial)

        return ActionResult(
            ok=True,
            method=method,
            selector_key=key,
            label=label,
            point=pt,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            message=f"Đã nhập text vào [{label}] tại {pt} ({method})",
        )

    def open_screen(
        self,
        instance: MuMuInstance,
        screen_key_or_uri: str,
        *,
        params: dict[str, Any] | None = None,
        wait_activity: str | None = None,
        timeout: float = 8.0,
    ) -> ActionResult:
        """Open a public Android Activity or Deep Link via `adb shell am start`."""
        t0 = time.perf_counter()
        self.mumu.connect(instance)
        serial = instance.serial
        spec = self.selectors.screen_intent(screen_key_or_uri)

        if spec and "component" in spec:
            cmd = ["shell", "am", "start", "-n", str(spec["component"])]
            target_desc = str(spec["component"])
        elif spec and "uri_template" in spec:
            uri = str(spec["uri_template"]).format(**(params or {}))
            action = str(spec.get("action") or "android.intent.action.VIEW")
            cmd = ["shell", "am", "start", "-a", action, "-d", shlex.quote(uri)]
            target_desc = uri
        else:
            cmd = ["shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", shlex.quote(screen_key_or_uri)]
            target_desc = screen_key_or_uri

        try:
            self.mumu._adb(cmd, serial=serial, timeout=12)
        except Exception as exc:
            artifacts = self.capture_error_artifacts(serial, f"open_{screen_key_or_uri}")
            return ActionResult(
                ok=False,
                method="failed",
                selector_key=screen_key_or_uri,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                error_artifacts=artifacts,
                message=f"Không mở được Intent '{target_desc}': {exc}",
            )

        if wait_activity:
            deadline = time.monotonic() + max(0.5, float(timeout))
            while time.monotonic() < deadline:
                focus = self.mumu.get_current_focus(serial)
                if wait_activity in focus:
                    return ActionResult(
                        ok=True,
                        method="intent",
                        selector_key=screen_key_or_uri,
                        label=target_desc,
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        message=f"Đã mở Intent '{target_desc}' -> {wait_activity}",
                    )
                time.sleep(0.2)
            artifacts = self.capture_error_artifacts(serial, f"open_wait_{wait_activity}")
            return ActionResult(
                ok=False,
                method="failed",
                selector_key=screen_key_or_uri,
                label=target_desc,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                error_artifacts=artifacts,
                message=f"Đã gọi Intent '{target_desc}' nhưng chưa vào {wait_activity}",
            )

        return ActionResult(
            ok=True,
            method="intent",
            selector_key=screen_key_or_uri,
            label=target_desc,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            message=f"Đã mở Intent '{target_desc}'",
        )

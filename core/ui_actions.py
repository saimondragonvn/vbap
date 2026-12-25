"""Unified selector-first, window-independent UI Action Layer for MuMu/ADB automation.

Design goals for 8GB RAM hosts:
- Send all input strictly through Android-internal uiautomator2 JSON-RPC / ADB (immune to Windows resize/minimize).
- Resolve selectors from `config/selectors.json` (resourceId -> description -> text -> xpath).
- Use relative ratios `(x_ratio, y_ratio)` multiplied by live `wm size` only as fallback (zero hardcoded 900x1600 pixels).
- Avoid continuous screenshot polling; capture PNG + XML artifacts into `logs/errors/` ONLY on failure.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from mumu_controller import MuMuController, MuMuInstance

logger = logging.getLogger("vbap.ui_actions")

DEFAULT_SELECTORS_PATH = Path(__file__).resolve().parent.parent / "config" / "selectors.json"
DEFAULT_ERROR_LOG_DIR = Path(__file__).resolve().parent.parent / "logs" / "errors"
DEFAULT_DEBUG_CLICK_DIR = Path(__file__).resolve().parent.parent / "logs" / "debug_clicks"


@dataclass(frozen=True)
class ActionResult:
    ok: bool
    method: str  # "u2_selector" | "u2_xpath" | "tier1_u2_click" | "tier2_adb_tap" | "tier3_adb_swipe" | "single_shot_locked" | "ratio_fallback" | "intent" | "failed"
    selector_key: str
    label: str = ""
    point: tuple[int, int] | None = None
    elapsed_ms: float = 0.0
    error_artifacts: dict[str, str] | None = None
    message: str = ""
    bounds: tuple[int, int, int, int] | None = None
    tier_used: int = 0
    verified: bool = False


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
        debug_click_dir: str | Path = DEFAULT_DEBUG_CLICK_DIR,
    ):
        self.mumu = mumu
        self.selectors = SelectorStore(selectors_path)
        self.error_log_dir = Path(error_log_dir)
        self.debug_click_dir = Path(debug_click_dir)
        self._single_shot_locks: set[str] = set()

    def reset_single_shot(self, key: str | None = None) -> None:
        """Clear one or all single-shot click locks (e.g. when starting a brand-new phone order)."""
        if key is None:
            self._single_shot_locks.clear()
        else:
            self._single_shot_locks.discard(key)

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
        step_poll = max(0.05, float(poll_interval))
        wait_s = max(0.0, float(timeout))
        deadline = time.monotonic() + wait_s
        max_polls = max(2, int(wait_s / step_poll) + 8)
        polls = 0
        while polls < max_polls and (polls == 0 or time.monotonic() <= deadline):
            polls += 1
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
            time.sleep(min(step_poll, remaining))
        return None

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
        step_poll = max(0.05, float(poll_interval))
        wait_s = max(0.0, float(timeout))
        deadline = time.monotonic() + wait_s
        max_polls = max(2, int(wait_s / step_poll) + 8)
        polls = 0
        while polls < max_polls and (polls == 0 or time.monotonic() <= deadline):
            polls += 1
            if stop_check and stop_check():
                return False
            if self.find_element(serial, selector_key_or_spec, timeout=0.0) is None:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(step_poll, remaining))
        return False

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
                timeout=15,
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

    @staticmethod
    def _node_matches_spec(attrib: dict[str, str], spec: dict[str, Any]) -> bool:
        rid = (attrib.get("resource-id") or "").strip()
        txt = (attrib.get("text") or "").strip()
        desc = (attrib.get("content-desc") or "").strip()
        cls = (attrib.get("class") or "").strip()
        is_en = attrib.get("enabled", "true") == "true"
        is_clk = attrib.get("clickable") == "true"

        if "resourceId" in spec:
            want_rid = str(spec["resourceId"]).strip()
            if rid != want_rid and not rid.endswith(f":id/{want_rid}"):
                return False
        if "resourceIdMatches" in spec and not re.search(str(spec["resourceIdMatches"]), rid):
            return False
        if "text" in spec and txt != str(spec["text"]):
            return False
        if "textContains" in spec and str(spec["textContains"]).lower() not in txt.lower():
            return False
        if "textMatches" in spec and not re.search(str(spec["textMatches"]), txt):
            return False
        if "description" in spec and desc != str(spec["description"]):
            return False
        if "descriptionContains" in spec and str(spec["descriptionContains"]).lower() not in desc.lower():
            return False
        if "descriptionMatches" in spec and not re.search(str(spec["descriptionMatches"]), desc):
            return False
        if "className" in spec and cls != str(spec["className"]):
            return False
        if "enabled" in spec and is_en != bool(spec["enabled"]):
            return False
        if "clickable" in spec and is_clk != bool(spec["clickable"]):
            return False
        return True

    def _resolve_clickable_from_xml(
        self,
        xml_text: str,
        specs: list[dict[str, Any]],
        *,
        screen_w: int,
        screen_h: int,
        min_y: int = 0,
        max_y: int | None = None,
        prefer_bottom: bool = False,
        max_parent_levels: int = 3,
    ) -> dict[str, Any] | None:
        """
        Match selector in raw XML and walk up to `max_parent_levels` ancestors if the matched
        leaf node (e.g. React Native TextView) has clickable='false' while its parent owns the click.
        """
        if not xml_text:
            return None
        idx = xml_text.find("<?xml")
        if idx != -1:
            xml_text = xml_text[idx:]
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return None

        parent_map: dict[ET.Element, ET.Element] = {
            child: parent for parent in root.iter("node") for child in parent
        }
        hi_y = screen_h if max_y is None else max_y

        for spec in specs:
            if "xpath" in spec:
                continue
            # Also try a relaxed copy without `clickable=True` so we can parent-walk from non-clickable TextViews
            probe_specs = [spec]
            if spec.get("clickable") is True:
                relaxed = {k: v for k, v in spec.items() if k != "clickable"}
                if relaxed:
                    probe_specs.append(relaxed)

            for p_spec in probe_specs:
                matches: list[dict[str, Any]] = []
                for node in root.iter("node"):
                    if not self._node_matches_spec(node.attrib, p_spec):
                        continue
                    rect = _bounds_to_rect(node.attrib.get("bounds", ""))
                    if not rect:
                        continue
                    cx, cy = _rect_center(rect)
                    if cy < min_y or cy > hi_y:
                        continue

                    target_node = node
                    target_rect = rect
                    walk_depth = 0
                    if target_node.attrib.get("clickable") != "true":
                        cur = node
                        for depth in range(1, max_parent_levels + 1):
                            anc = parent_map.get(cur)
                            if anc is None:
                                break
                            anc_rect = _bounds_to_rect(anc.attrib.get("bounds", ""))
                            if anc_rect and anc.attrib.get("clickable") == "true" and anc.attrib.get("enabled", "true") == "true":
                                aw, ah = anc_rect[2] - anc_rect[0], anc_rect[3] - anc_rect[1]
                                # Skip root fullscreen containers
                                if not (aw >= int(screen_w * 0.96) and ah >= int(screen_h * 0.85)):
                                    target_node = anc
                                    target_rect = anc_rect
                                    walk_depth = depth
                                    break
                            cur = anc

                    lbl = (
                        (target_node.attrib.get("content-desc") or "").strip()
                        or (node.attrib.get("content-desc") or "").strip()
                        or (node.attrib.get("text") or "").strip()
                        or (target_node.attrib.get("resource-id") or "").strip()
                        or "element"
                    )
                    matches.append(
                        {
                            "bounds": target_rect,
                            "center": _rect_center(target_rect),
                            "label": lbl,
                            "clickable": target_node.attrib.get("clickable") == "true",
                            "enabled": target_node.attrib.get("enabled", "true") == "true",
                            "walk_depth": walk_depth,
                            "target_desc": (target_node.attrib.get("content-desc") or "").strip(),
                            "target_rid": (target_node.attrib.get("resource-id") or "").strip(),
                        }
                    )
                if matches:
                    matches.sort(key=lambda item: item["center"][1], reverse=prefer_bottom)
                    return matches[0]
        return None

    def _capture_debug_click_artifact(
        self,
        serial: str,
        selector_key: str,
        point: tuple[int, int] | None,
        bounds: tuple[int, int, int, int] | None,
        note: str = "",
    ) -> dict[str, str]:
        """Save XML dump + annotated PNG (red bounding box + crosshair at (cx, cy)) into `logs/debug_clicks/`."""
        self.debug_click_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:-3]
        base = self.debug_click_dir / f"{stamp}_{_safe_tag(selector_key)}"
        saved: dict[str, str] = {}

        # 1. XML hierarchy dump
        try:
            xml_text = self.mumu.dump_ui_xml(serial, timeout=6, retries=1, compressed=False)
            xml_path = base.with_suffix(".xml")
            xml_path.write_text(xml_text, encoding="utf-8")
            saved["xml"] = str(xml_path)
        except Exception:
            pass

        # 2. Screenshot PNG with red rectangle around bounds + red crosshair around (cx, cy)
        png_path = base.with_suffix(".png")
        pil_img = None
        try:
            dev = self.mumu.get_u2_device(serial)
            if dev is not None:
                with self.mumu._get_serial_lock(serial):
                    pil_img = dev.screenshot()
        except Exception:
            pil_img = None

        if pil_img is None:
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
                    try:
                        from PIL import Image

                        pil_img = Image.open(png_path)
                        pil_img.load()
                    except Exception:
                        saved["png"] = str(png_path)
                        return saved
            except Exception:
                pass

        if pil_img is not None:
            try:
                from PIL import ImageDraw

                img = pil_img.convert("RGB")
                draw = ImageDraw.Draw(img)
                if bounds is not None:
                    draw.rectangle(bounds, outline=(239, 68, 68), width=4)
                if point is not None:
                    cx, cy = point
                    r = 18
                    draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(239, 68, 68), width=3)
                    draw.line((cx - r - 8, cy, cx + r + 8, cy), fill=(239, 68, 68), width=3)
                    draw.line((cx, cy - r - 8, cx, cy + r + 8), fill=(239, 68, 68), width=3)
                img.save(str(png_path))
                img.close()
                saved["png"] = str(png_path)
            except Exception:
                try:
                    pil_img.save(str(png_path))
                    saved["png"] = str(png_path)
                except Exception:
                    pass
            finally:
                try:
                    pil_img.close()
                except Exception:
                    pass

        if note:
            saved["note"] = note
        return saved

    def _check_post_click_verified(
        self,
        serial: str,
        selector_key_or_spec: str | dict[str, Any] | list[dict[str, Any]],
        *,
        expect_gone: bool,
        expect_appear: str | dict[str, Any] | list[dict[str, Any]] | None,
        verify_fn: Callable[[], bool] | None,
        wait_timeout: float,
        stop_check: Callable[[], bool] | None = None,
    ) -> bool:
        """Poll screen state up to `wait_timeout` to verify that a click genuinely took effect."""
        wait_s = max(0.2, float(wait_timeout))
        deadline = time.monotonic() + wait_s
        max_polls = max(3, int(wait_s / 0.15) + 8)
        polls = 0
        while polls < max_polls and (polls == 0 or time.monotonic() <= deadline):
            polls += 1
            if stop_check and stop_check():
                return False
            if verify_fn is not None:
                try:
                    if verify_fn():
                        return True
                except Exception:
                    pass
            if expect_appear is not None:
                if self.find_element(serial, expect_appear, timeout=0.0) is not None:
                    return True
            if expect_gone:
                if self.find_element(serial, selector_key_or_spec, timeout=0.0) is None:
                    return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(0.2, remaining))
        return False

    def smart_click(
        self,
        instance: MuMuInstance,
        selector_key_or_spec: str | dict[str, Any] | list[dict[str, Any]],
        *,
        timeout: float = 5.0,
        settle_delay: float = 0.25,
        min_y_ratio: float | None = None,
        max_y_ratio: float | None = None,
        y_ratio_in_bounds: float | None = None,
        require_clickable: bool = False,
        prefer_bottom: bool = False,
        allow_hide_keyboard: bool = True,
        expect_gone: bool = False,
        expect_appear: str | dict[str, Any] | list[dict[str, Any]] | None = None,
        verify_fn: Callable[[], bool] | None = None,
        verify_timeout: float = 1.4,
        single_shot: bool = False,
        single_shot_key: str | None = None,
        on_log: Callable[[str], None] | None = None,
        capture_on_error: bool = True,
        stop_check: Callable[[], bool] | None = None,
    ) -> ActionResult:
        """
        Window-independent 3-tier resilient click engine with post-click verification and single-shot guard:
          - Pre-check: wait for element -> settle 0.2-0.3s -> auto-hide IME if covering bounds.
          - Tier 1: u2 `.click()` (auto-walks up <= 3 parent levels if matched leaf is non-clickable TextView).
          - Tier 2: ADB physical `input tap cx cy` computed dynamically from live element `bounds`.
          - Tier 3: ADB short touch `input swipe cx cy cx cy 80` for stubborn React Native buttons.
          - Single-shot protection (`single_shot=True`): locks after confirmed dispatch so OTP submit can NEVER fire twice.
          - On total failure: captures red-boxed PNG + XML into `logs/debug_clicks/`.
        """
        t0 = time.perf_counter()
        self.mumu.connect(instance)
        serial = instance.serial
        key, specs, _fallback, cfg_min_y, cfg_max_y = self._resolve_spec(selector_key_or_spec)
        entry = self.selectors.element(key) if isinstance(selector_key_or_spec, str) else {}
        lo_y_r = cfg_min_y if min_y_ratio is None else float(min_y_ratio)
        hi_y_r = cfg_max_y if max_y_ratio is None else float(max_y_ratio)
        y_in_b = (
            float(y_ratio_in_bounds)
            if y_ratio_in_bounds is not None
            else float(entry.get("y_ratio_in_bounds", 0.5))
        )
        y_in_b = max(0.15, min(0.85, y_in_b))
        shot_lock_id = single_shot_key or f"{serial}:{key}"
        has_verify = bool(expect_gone or expect_appear is not None or verify_fn is not None)

        def _emit(msg: str) -> None:
            logger.info(msg)
            if on_log is not None:
                try:
                    on_log(msg)
                except Exception:
                    pass

        # 0. Single-shot lock guard (hard lock against duplicate OTP dispatch)
        if single_shot:
            if shot_lock_id in self._single_shot_locks:
                msg = f"[SMART_CLICK] [KHÓA SINGLE_SHOT: {key}] Đã bấm trước đó -> chặn bấm lặp bảo vệ số thuê"
                _emit(msg)
                return ActionResult(
                    ok=True,
                    method="single_shot_locked",
                    selector_key=key,
                    label=key,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    message=msg,
                    tier_used=0,
                    verified=True,
                )
            # If expected target screen already appeared before clicking, lock & skip click!
            already_done = False
            if verify_fn is not None:
                try:
                    already_done = bool(verify_fn())
                except Exception:
                    already_done = False
            elif expect_appear is not None:
                already_done = self.find_element(serial, expect_appear, timeout=0.0) is not None
            if already_done:
                self._single_shot_locks.add(shot_lock_id)
                msg = f"[SMART_CLICK] [KHÓA SINGLE_SHOT: {key}] Trạng thái đích đã xuất hiện sẵn -> khóa không bấm lại"
                _emit(msg)
                return ActionResult(
                    ok=True,
                    method="single_shot_locked",
                    selector_key=key,
                    label=key,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    message=msg,
                    tier_used=0,
                    verified=True,
                )

        # 1. Locate element (u2 fast lookup -> XML + 3-level parent walk)
        w, h = self.screen_size(serial)
        min_y_px = int(round(h * lo_y_r))
        max_y_px = int(round(h * hi_y_r))

        def _locate(wait_s: float) -> tuple[Any | None, tuple[int, int, int, int] | None, str, bool, bool, int, str, str]:
            """Return (u2_el, bounds, label, is_clickable, is_enabled, walk_depth, target_desc, target_rid)."""
            hit = self.find_element(
                serial,
                selector_key_or_spec,
                timeout=wait_s,
                min_y_ratio=lo_y_r,
                max_y_ratio=hi_y_r,
                require_clickable=require_clickable,
                prefer_bottom=prefer_bottom,
                stop_check=stop_check,
            )
            if hit is not None:
                el, pt, lbl, _is_xp = hit
                info = {}
                try:
                    info = el.info or {}
                except Exception:
                    info = {}
                rect = _bounds_to_rect(info.get("bounds")) or (pt[0] - 10, pt[1] - 10, pt[0] + 10, pt[1] + 10)
                is_clk = bool(info.get("clickable", True))
                is_en = bool(info.get("enabled", True))
                if not is_clk:
                    # Matched non-clickable leaf (Type B) -> walk up <= 3 parent levels in XML!
                    try:
                        xml_now = self.mumu.dump_ui_xml(serial, timeout=4, retries=1, compressed=False)
                        xml_hit = self._resolve_clickable_from_xml(
                            xml_now,
                            specs,
                            screen_w=w,
                            screen_h=h,
                            min_y=min_y_px,
                            max_y=max_y_px,
                            prefer_bottom=prefer_bottom,
                            max_parent_levels=3,
                        )
                        if xml_hit is not None:
                            return (
                                el,
                                xml_hit["bounds"],
                                xml_hit["label"],
                                bool(xml_hit["clickable"]),
                                bool(xml_hit["enabled"]),
                                int(xml_hit["walk_depth"]),
                                str(xml_hit["target_desc"]),
                                str(xml_hit["target_rid"]),
                            )
                    except Exception:
                        pass
                return el, rect, lbl, is_clk, is_en, 0, str(info.get("contentDescription") or ""), str(info.get("resourceName") or "")

            # Fallback: XML hierarchy scan with 3-level parent walk (covers disabled u2 or non-clickable leaf)
            try:
                xml_now = self.mumu.dump_ui_xml(serial, timeout=5, retries=1, compressed=False)
                xml_hit = self._resolve_clickable_from_xml(
                    xml_now,
                    specs,
                    screen_w=w,
                    screen_h=h,
                    min_y=min_y_px,
                    max_y=max_y_px,
                    prefer_bottom=prefer_bottom,
                    max_parent_levels=3,
                )
                if xml_hit is not None:
                    return (
                        None,
                        xml_hit["bounds"],
                        xml_hit["label"],
                        bool(xml_hit["clickable"]),
                        bool(xml_hit["enabled"]),
                        int(xml_hit["walk_depth"]),
                        str(xml_hit["target_desc"]),
                        str(xml_hit["target_rid"]),
                    )
            except Exception:
                pass
            return None, None, key, False, False, 0, "", ""

        el, bounds, label, is_clk, is_en, walk_depth, target_desc, target_rid = _locate(timeout)
        if bounds is None:
            _emit(f"[KHÔNG TÌM THẤY selector={key}] [bounds=None] [Tầng=0] [THẤT BẠI]")
            artifacts = (
                self._capture_debug_click_artifact(serial, key, None, None, note="Selector not found")
                if capture_on_error
                else None
            )
            return ActionResult(
                ok=False,
                method="failed",
                selector_key=key,
                label=key,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                error_artifacts=artifacts,
                message=f"Không tìm thấy phần tử '{key}'",
                tier_used=0,
                verified=False,
            )

        # 2. Animation settle buffer (0.2-0.3s) + keyboard occlusion check
        if settle_delay > 0:
            time.sleep(min(0.35, max(0.0, float(settle_delay))))

        if allow_hide_keyboard and bounds[3] > int(round(h * 0.52)):
            is_ime_fn = getattr(self.mumu, "is_keyboard_shown", None)
            hide_ime_fn = getattr(self.mumu, "hide_keyboard_if_shown", None)
            if callable(is_ime_fn) and callable(hide_ime_fn):
                try:
                    if is_ime_fn(serial):
                        hide_ime_fn(serial)
                        time.sleep(0.25)
                        el2, bounds2, label2, is_clk2, is_en2, walk2, tdesc2, trid2 = _locate(1.2)
                        if bounds2 is not None:
                            el, bounds, label, is_clk, is_en, walk_depth, target_desc, target_rid = (
                                el2,
                                bounds2,
                                label2,
                                is_clk2,
                                is_en2,
                                walk2,
                                tdesc2,
                                trid2,
                            )
                except Exception:
                    pass

        def _point_from_bounds(rect: tuple[int, int, int, int]) -> tuple[int, int]:
            px = (rect[0] + rect[2]) // 2
            py = int(round(rect[1] + (rect[3] - rect[1]) * y_in_b))
            py = max(rect[1] + 1, min(rect[3] - 1, py)) if rect[3] - rect[1] > 2 else (rect[1] + rect[3]) // 2
            return px, py

        cx, cy = _point_from_bounds(bounds)
        _emit(
            f"[TÌM THẤY selector={key} ({label})] [bounds={list(bounds)}] "
            f"[tap=({cx},{cy}) walk={walk_depth} single_shot={single_shot}]"
        )

        # 3. Tier 1 — u2 UI Click (directly on clickable+enabled node, or resolved clickable parent <= 3 levels)
        #    Skip u2.click() when node is disabled (e.g. RN picker EditText en=false) to avoid 10s UiObject hang -> jump to Tier 2 ADB Tap!
        tier1_executed = False
        dev = self.mumu.get_u2_device(serial)
        try:
            click_obj = None
            if el is not None and walk_depth == 0 and is_clk and is_en:
                click_obj = el
            elif dev is not None and is_clk and is_en:
                if target_rid:
                    cand = dev(resourceId=target_rid, clickable=True)
                    if cand.exists:
                        click_obj = cand
                elif target_desc:
                    cand = dev(description=target_desc, clickable=True)
                    if cand.exists:
                        click_obj = cand
            if click_obj is not None:
                with self.mumu._get_serial_lock(serial):
                    click_obj.click()
                tier1_executed = True
        except Exception:
            tier1_executed = False

        if tier1_executed:
            if not has_verify:
                if single_shot:
                    self._single_shot_locks.add(shot_lock_id)
                _emit(f"[TÌM THẤY {key}] [bounds={list(bounds)}] [Tầng 1: u2.click] [XÁC NHẬN ĂN LỆNH]")
                return ActionResult(
                    ok=True,
                    method="tier1_u2_click",
                    selector_key=key,
                    label=label,
                    point=(cx, cy),
                    bounds=bounds,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    message=f"Đã bấm [{label}] qua Tầng 1 (u2.click, walk={walk_depth}) tại ({cx}, {cy})",
                    tier_used=1,
                    verified=True,
                )
            if self._check_post_click_verified(
                serial,
                selector_key_or_spec,
                expect_gone=expect_gone,
                expect_appear=expect_appear,
                verify_fn=verify_fn,
                wait_timeout=max(verify_timeout, 2.2) if single_shot else verify_timeout,
                stop_check=stop_check,
            ):
                if single_shot:
                    self._single_shot_locks.add(shot_lock_id)
                _emit(f"[TÌM THẤY {key}] [bounds={list(bounds)}] [Tầng 1: u2.click] [XÁC NHẬN ĂN LỆNH]")
                return ActionResult(
                    ok=True,
                    method="tier1_u2_click",
                    selector_key=key,
                    label=label,
                    point=(cx, cy),
                    bounds=bounds,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    message=f"Đã bấm [{label}] qua Tầng 1 (u2.click) & xác minh ăn lệnh tại ({cx}, {cy})",
                    tier_used=1,
                    verified=True,
                )
            _emit(f"[TÌM THẤY {key}] [bounds={list(bounds)}] [Tầng 1: u2.click chưa đổi màn -> leo Tầng 2 ADB Tap]")
            # For single_shot: ONLY escalate if original element is STILL visible & enabled (proves Tier 1 was ignored)
            if single_shot and self.find_element(serial, selector_key_or_spec, timeout=0.0) is None:
                self._single_shot_locks.add(shot_lock_id)
                _emit(f"[KHÓA SINGLE_SHOT: {key}] Nút đã biến mất sau Tầng 1 -> dừng leo tầng tránh bấm đúp")
                return ActionResult(
                    ok=True,
                    method="tier1_u2_click",
                    selector_key=key,
                    label=label,
                    point=(cx, cy),
                    bounds=bounds,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    message=f"Single-shot [{label}] đã xử lý ở Tầng 1",
                    tier_used=1,
                    verified=True,
                )

        # 4. Tier 2 — ADB Physical Tap at live bounds center (100% immune to minimized PC window)
        self.mumu.adb_tap(serial, cx, cy)
        if not has_verify:
            if single_shot:
                self._single_shot_locks.add(shot_lock_id)
            _emit(f"[TÌM THẤY {key}] [bounds={list(bounds)}] [Tầng 2: ADB Tap ({cx},{cy})] [XÁC NHẬN ĂN LỆNH]")
            return ActionResult(
                ok=True,
                method="tier2_adb_tap",
                selector_key=key,
                label=label,
                point=(cx, cy),
                bounds=bounds,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                message=f"Đã bấm [{label}] qua Tầng 2 (ADB tap) tại ({cx}, {cy})",
                tier_used=2,
                verified=True,
            )

        if self._check_post_click_verified(
            serial,
            selector_key_or_spec,
            expect_gone=expect_gone,
            expect_appear=expect_appear,
            verify_fn=verify_fn,
            wait_timeout=max(verify_timeout, 2.2) if single_shot else verify_timeout,
            stop_check=stop_check,
        ):
            if single_shot:
                self._single_shot_locks.add(shot_lock_id)
            _emit(f"[TÌM THẤY {key}] [bounds={list(bounds)}] [Tầng 2: ADB Tap ({cx},{cy})] [XÁC NHẬN ĂN LỆNH]")
            return ActionResult(
                ok=True,
                method="tier2_adb_tap",
                selector_key=key,
                label=label,
                point=(cx, cy),
                bounds=bounds,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                message=f"Đã bấm [{label}] qua Tầng 2 (ADB tap) & xác minh ăn lệnh tại ({cx}, {cy})",
                tier_used=2,
                verified=True,
            )

        if single_shot and self.find_element(serial, selector_key_or_spec, timeout=0.0) is None:
            self._single_shot_locks.add(shot_lock_id)
            _emit(f"[KHÓA SINGLE_SHOT: {key}] Nút đã biến mất sau Tầng 2 -> dừng leo tầng tránh bấm đúp")
            return ActionResult(
                ok=True,
                method="tier2_adb_tap",
                selector_key=key,
                label=label,
                point=(cx, cy),
                bounds=bounds,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                message=f"Single-shot [{label}] đã xử lý ở Tầng 2",
                tier_used=2,
                verified=True,
            )

        # 5. Tier 3 — ADB Short Touch Swipe (80ms real finger press)
        _emit(f"[TÌM THẤY {key}] [bounds={list(bounds)}] [Tầng 2 chưa đổi màn -> leo Tầng 3 ADB Swipe 80ms]")
        self.mumu.adb_swipe(serial, cx, cy, cx, cy, 80)
        if self._check_post_click_verified(
            serial,
            selector_key_or_spec,
            expect_gone=expect_gone,
            expect_appear=expect_appear,
            verify_fn=verify_fn,
            wait_timeout=max(verify_timeout, 2.2) if single_shot else verify_timeout,
            stop_check=stop_check,
        ):
            if single_shot:
                self._single_shot_locks.add(shot_lock_id)
            _emit(f"[TÌM THẤY {key}] [bounds={list(bounds)}] [Tầng 3: ADB Swipe 80ms ({cx},{cy})] [XÁC NHẬN ĂN LỆNH]")
            return ActionResult(
                ok=True,
                method="tier3_adb_swipe",
                selector_key=key,
                label=label,
                point=(cx, cy),
                bounds=bounds,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                message=f"Đã bấm [{label}] qua Tầng 3 (ADB swipe 80ms) & xác minh ăn lệnh tại ({cx}, {cy})",
                tier_used=3,
                verified=True,
            )

        # 6. All 3 tiers failed verification -> save red-boxed PNG + XML to logs/debug_clicks/
        _emit(f"[TÌM THẤY {key}] [bounds={list(bounds)}] [Tầng 1→2→3] [THẤT BẠI — Lưu debug artifact]")
        artifacts = (
            self._capture_debug_click_artifact(
                serial,
                key,
                (cx, cy),
                bounds,
                note=f"Failed all 3 click tiers for {key} at ({cx}, {cy})",
            )
            if capture_on_error
            else None
        )
        return ActionResult(
            ok=False,
            method="failed",
            selector_key=key,
            label=label,
            point=(cx, cy),
            bounds=bounds,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            error_artifacts=artifacts,
            message=f"Bấm '{key}' ({label}) thất bại sau cả 3 tầng tại ({cx}, {cy})",
            tier_used=3,
            verified=False,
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
        step_poll = max(0.05, float(poll_interval))
        wait_s = max(0.2, float(timeout))
        deadline = time.monotonic() + wait_s
        max_polls = max(3, int(wait_s / step_poll) + 8)
        polls = 0
        last_act = ""
        while polls < max_polls and (polls == 0 or time.monotonic() <= deadline):
            polls += 1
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
            time.sleep(min(step_poll, remaining))
        return last_act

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
            wait_s = max(0.5, float(timeout))
            deadline = time.monotonic() + wait_s
            max_polls = max(4, int(wait_s / 0.2) + 8)
            polls = 0
            while time.monotonic() < deadline and polls < max_polls:
                polls += 1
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

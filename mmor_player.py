"""Parser & replayer for MuMuPlayer 12 Operation Recorder (.mmor) macro files."""

from __future__ import annotations

import json
import math
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from mumu_controller import MuMuController, MuMuError, MuMuInstance

DEFAULT_MMOR_DIR = Path(os.getenv("APPDATA", "")) / "Netease" / "MuMuPlayerGlobal" / "data" / "gameScript"


@dataclass(frozen=True)
class MmorInfo:
    path: Path
    name: str
    resolution_x: int
    resolution_y: int
    total_ms: int
    step_count: int

    @property
    def label(self) -> str:
        secs = self.total_ms // 1000
        mins, rem = divmod(secs, 60)
        return f"{self.name} ({mins}m{rem:02d}s | {self.step_count} bước)"


@dataclass(frozen=True)
class MmorStep:
    at_ms: int
    kind: str  # "tap" | "swipe" | "text" | "backspace"
    rx1: float = 0.0
    ry1: float = 0.0
    rx2: float = 0.0
    ry2: float = 0.0
    duration_ms: int = 0
    text: str = ""
    count: int = 1


_PRESS_REL_RE = re.compile(r"^press_rel:\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*\)$")


def discover_mmor_files(folder: Path = DEFAULT_MMOR_DIR) -> list[Path]:
    """Return sorted list of .mmor script files in MuMuPlayer's gameScript directory."""
    if not folder.exists():
        return []
    files = sorted(folder.glob("*.mmor"), key=lambda p: (p.name.lower() != "vbap(1).mmor", p.name.lower()))
    return files


def parse_mmor_file(path: Path) -> tuple[MmorInfo, list[MmorStep]]:
    """Parse a MuMuPlayer 12 .mmor JSON recording into high-level replayable steps."""
    if not path.exists():
        raise MuMuError(f"Không tìm thấy file macro .mmor: {path}")

    raw = json.loads(path.read_text(encoding="utf-8"))
    info_raw = raw.get("info") or {}
    res_x = int(info_raw.get("resolution_x") or 0)
    res_y = int(info_raw.get("resolution_y") or 0)
    total_ms = int(info_raw.get("total_running_time") or 0)
    actions = raw.get("actions") or []

    # Active fingers: fid -> [start_ms, rx0, ry0, last_rx, last_ry]
    active: dict[str, list[float]] = {}
    raw_steps: list[MmorStep] = []
    cur_ms = 0

    for act in actions:
        cur_ms += int(act.get("timing") or 0)
        atype = act.get("type", "")
        data = str(act.get("data") or "")
        fid = str(act.get("extra1") or "0")

        if atype == "touch":
            m = _PRESS_REL_RE.match(data)
            if m:
                rx = max(0.0, min(1.0, float(m.group(1))))
                ry = max(0.0, min(1.0, float(m.group(2))))
                if fid not in active:
                    active[fid] = [float(cur_ms), rx, ry, rx, ry]
                else:
                    active[fid][3] = rx
                    active[fid][4] = ry
            elif data == "release":
                if fid in active:
                    start_ms, rx0, ry0, rx1, ry1 = active.pop(fid)
                    dur = max(50, int(cur_ms - start_ms))
                    rel_dist = math.hypot(rx1 - rx0, ry1 - ry0)
                    if rel_dist <= 0.015 and dur < 350:
                        raw_steps.append(MmorStep(at_ms=int(start_ms), kind="tap", rx1=rx0, ry1=ry0))
                    else:
                        raw_steps.append(
                            MmorStep(
                                at_ms=int(start_ms),
                                kind="swipe",
                                rx1=rx0,
                                ry1=ry0,
                                rx2=rx1,
                                ry2=ry1,
                                duration_ms=min(dur, 2500),
                            )
                        )
        elif atype == "input_method":
            if data.startswith("text_inject:"):
                injected = data[len("text_inject:") :]
                if injected:
                    raw_steps.append(MmorStep(at_ms=cur_ms, kind="text", text=injected))
            elif data == "text_control:BACKSPACE":
                raw_steps.append(MmorStep(at_ms=cur_ms, kind="backspace", count=1))

    # Flush any un-released fingers
    for start_ms, rx0, ry0, rx1, ry1 in active.values():
        rel_dist = math.hypot(rx1 - rx0, ry1 - ry0)
        if rel_dist <= 0.015:
            raw_steps.append(MmorStep(at_ms=int(start_ms), kind="tap", rx1=rx0, ry1=ry0))
        else:
            raw_steps.append(MmorStep(at_ms=int(start_ms), kind="swipe", rx1=rx0, ry1=ry0, rx2=rx1, ry2=ry1, duration_ms=300))

    raw_steps.sort(key=lambda s: s.at_ms)

    # Coalesce consecutive short single-char text injections & consecutive backspaces
    merged: list[MmorStep] = []
    for step in raw_steps:
        if (
            merged
            and step.kind == "text"
            and merged[-1].kind == "text"
            and len(step.text) == 1
            and (step.at_ms - merged[-1].at_ms) <= 600
        ):
            prev = merged[-1]
            merged[-1] = MmorStep(at_ms=prev.at_ms, kind="text", text=prev.text + step.text)
        elif (
            merged
            and step.kind == "backspace"
            and merged[-1].kind == "backspace"
            and (step.at_ms - merged[-1].at_ms) <= 600
        ):
            prev = merged[-1]
            merged[-1] = MmorStep(at_ms=prev.at_ms, kind="backspace", count=prev.count + step.count)
        else:
            merged.append(step)

    info = MmorInfo(
        path=path,
        name=path.stem,
        resolution_x=res_x,
        resolution_y=res_y,
        total_ms=total_ms or cur_ms,
        step_count=len(merged),
    )
    return info, merged


def _interruptible_sleep(seconds: float, stop_check: Callable[[], bool] | None) -> bool:
    """Sleep in 0.1s slices; returns True if interrupted by stop_check."""
    if seconds <= 0:
        return bool(stop_check and stop_check())
    wait_s = float(seconds)
    deadline = time.monotonic() + wait_s
    max_slices = max(4, int(wait_s / 0.1) + 12)
    slices = 0
    while time.monotonic() < deadline and slices < max_slices:
        slices += 1
        if stop_check and stop_check():
            return True
        rem = deadline - time.monotonic()
        if rem <= 0:
            return False
        time.sleep(min(0.1, rem))
    return bool(stop_check and stop_check())


class MmorPlayer:
    """Replays parsed MuMu .mmor steps directly to a target MuMu instance."""

    def __init__(self, mumu: MuMuController):
        self.mumu = mumu

    def play(
        self,
        instance: MuMuInstance,
        mmor_path: Path,
        speed: float = 1.0,
        stop_check: Callable[[], bool] | None = None,
        on_progress: Callable[[int, int, MmorStep], None] | None = None,
    ) -> str:
        info, steps = parse_mmor_file(mmor_path)
        if not steps:
            return f"File {info.name} không có bước nào."

        self.mumu.connect(instance)
        # Scale relative coordinates dynamically against live internal Android `wm size`
        live_w, live_h = self.mumu.get_screen_size(instance.serial)
        speed = max(0.25, min(5.0, float(speed)))
        prev_ms = 0
        total = len(steps)

        for idx, step in enumerate(steps, start=1):
            if stop_check and stop_check():
                return f"Đã dừng {info.name} tại bước {idx - 1}/{total}"

            delta_sec = max(0.0, (step.at_ms - prev_ms) / 1000.0) / speed
            prev_ms = step.at_ms
            if _interruptible_sleep(delta_sec, stop_check):
                return f"Đã dừng {info.name} tại bước {idx - 1}/{total}"

            if on_progress:
                on_progress(idx, total, step)

            if step.kind == "tap":
                px = max(0, min(live_w - 1, int(round(step.rx1 * live_w))))
                py = max(0, min(live_h - 1, int(round(step.ry1 * live_h))))
                self.mumu.adb_tap(instance.serial, px, py)
            elif step.kind == "swipe":
                x1 = max(0, min(live_w - 1, int(round(step.rx1 * live_w))))
                y1 = max(0, min(live_h - 1, int(round(step.ry1 * live_h))))
                x2 = max(0, min(live_w - 1, int(round(step.rx2 * live_w))))
                y2 = max(0, min(live_h - 1, int(round(step.ry2 * live_h))))
                dur = max(60, int(step.duration_ms / speed))
                self.mumu.adb_swipe(instance.serial, x1, y1, x2, y2, dur)
            elif step.kind == "backspace":
                self.mumu.adb_backspaces(instance.serial, step.count)
            elif step.kind == "text":
                self.mumu.input_unicode_text(instance, step.text)

        return f"Chạy xong macro {info.name} ({total}/{total} bước)"

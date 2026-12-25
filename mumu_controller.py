"""MuMuPlayer 12 discovery, window focus, and ADB UI input automation."""

from __future__ import annotations

import base64
import ctypes
import json
import re
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import uiautomator2 as _u2  # persistent resident HTTP UI server (~15x-40x faster than adb dump)
except Exception:
    _u2 = None


class MuMuError(RuntimeError):
    """Raised when MuMuPlayer or ADB operations fail."""


@dataclass(frozen=True)
class MuMuInstance:
    index: str
    name: str
    adb_host: str
    adb_port: int
    is_started: bool
    main_wnd: str = ""
    pid: int = 0

    @property
    def serial(self) -> str:
        return f"{self.adb_host}:{self.adb_port}"

    @property
    def label(self) -> str:
        state = "Đang chạy" if self.is_started else "Đã tắt"
        port_info = self.serial if self.adb_port else "chưa có ADB"
        return f"{self.name} (idx {self.index} | {port_info} | {state})"


PHONE_KEYWORDS = (
    "điện thoại",
    "dien thoai",
    "số điện thoại",
    "so dien thoai",
    "sdt",
    "sđt",
    "phone",
    "mobile",
    "09",
    "nhập số",
    "nhap so",
)

OTP_KEYWORDS = (
    "otp",
    "mã xác",
    "ma xac",
    "xác thực",
    "xac thuc",
    "code",
    "verify",
    "nhập mã",
    "nhap ma",
)


def _run_hidden(cmd: list[str], timeout: int = 15) -> subprocess.CompletedProcess[str]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    safe_timeout = min(15, max(1, int(timeout or 15)))
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=safe_timeout,
        creationflags=creationflags,
    )


def format_phone_for_input(phone: str, strip_leading_zero: bool = False) -> str:
    """Normalize phone digits and optionally strip leading 0 (for +84 prefix fields)."""
    digits = re.sub(r"\D+", "", phone)
    if digits.startswith("84") and len(digits) >= 11:
        digits = "0" + digits[2:]
    if strip_leading_zero and digits.startswith("0"):
        return digits[1:]
    return digits


_CLIPBOARD_LOCK = threading.Lock()


def copy_to_windows_clipboard(text: str) -> None:
    """Copy text to Windows clipboard using clip.exe (serialized against multi-VM races)."""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with _CLIPBOARD_LOCK:
        try:
            subprocess.run(
                ["clip"],
                input=text,
                text=True,
                encoding="utf-8",
                timeout=5,
                creationflags=creationflags,
                check=False,
            )
        except subprocess.TimeoutExpired:
            pass


DEFAULT_VBAP_PACKAGE = "com.halotimesgroup.vbap.app"
DEFAULT_VBAP_LAUNCHER = "com.halotimesgroup.vbap.app/com.halotimesgroup.vbap.SplashActivity"
DEFAULT_RECOVERY_CFG_PATH = Path(__file__).resolve().parent / "config" / "recovery.json"
ANR_HINTS = (
    "application not responding",
    "isn't responding",
    "not responding",
    "không phản hồi",
    "aerr_wait",
    "aerr_close",
)


def load_anti_freeze_config(path: str | Path = DEFAULT_RECOVERY_CFG_PATH) -> dict[str, Any]:
    """Load ANR recovery and low-RAM anti-freeze parameters from `config/recovery.json`."""
    defaults: dict[str, Any] = {
        "anr_recovery_enabled": True,
        "disable_animations_on_connect": True,
        "min_dump_interval_ms": 160,
        "u2_wait_timeout_seconds": 6.0,
        "anr_wait_before_force_close": 1,
        "anr_window_seconds": 45.0,
        "anr_wait_cooldown_seconds": 2.5,
        "relaunch_cooldown_seconds": 1.5,
        "vbap_max_pss_mb": 550.0,
        "trim_memory_on_health_check": True,
        "restart_on_high_pss_on_register": True,
        "low_ram_warn_free_gb": 1.2,
    }
    cfg_path = Path(path)
    if not cfg_path.exists():
        return defaults
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        section = raw.get("anti_freeze") if isinstance(raw, dict) else None
        if isinstance(section, dict):
            defaults.update({k: v for k, v in section.items() if k in defaults})
    except (OSError, json.JSONDecodeError):
        pass
    return defaults


def get_host_free_ram_gb() -> float | None:
    """Return available Windows physical RAM in GB via GlobalMemoryStatusEx (<1ms, no subprocess)."""
    try:
        class _MemStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        st = _MemStatus()
        st.dwLength = ctypes.sizeof(_MemStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return round(st.ullAvailPhys / (1024.0 ** 3), 2)
    except Exception:
        pass
    return None


def focus_mumu_window(main_wnd_hex: str) -> bool:
    """Bring the running MuMuPlayer window to the foreground on Windows."""
    if not main_wnd_hex:
        return False
    try:
        hwnd = int(main_wnd_hex, 16)
        user32 = ctypes.windll.user32
        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


class MuMuController:
    """Controls MuMuPlayer 12 instances through MuMuManager.exe and adb.exe."""

    _TRANSIENT_ADB_HINTS = (
        "not found",
        "device offline",
        "closed",
        "reset by peer",
        "broken pipe",
        "protocol fault",
        "no devices",
        "more than one",
        "cannot connect",
    )

    def __init__(self, adb_path: str, mumu_manager_path: str):
        self.adb_path = adb_path
        self.mumu_manager_path = mumu_manager_path
        # Global lock for MuMuManager.exe RPC calls so concurrent VMs never collide
        self._rpc_lock = threading.Lock()
        # Per-serial locks so two operations never race on the SAME VM (different VMs still run in parallel!)
        self._serial_locks_guard = threading.Lock()
        self._serial_locks: dict[str, threading.Lock] = {}
        self._screen_sizes: dict[str, tuple[int, int]] = {}
        # Persistent uiautomator2 HTTP sessions per VM serial (eliminates cold JVM boot per dump!)
        self._u2_guard = threading.Lock()
        self._u2_devices: dict[str, Any] = {}
        self._u2_failed: set[str] = set()
        self.use_u2: bool = _u2 is not None
        self._ui_actions: Any = None
        # Anti-freeze & ANR watchdog state (config-driven from config/recovery.json)
        self.anti_freeze: dict[str, Any] = load_anti_freeze_config()
        self._last_dump_ts: dict[str, float] = {}
        self._anr_history: dict[str, list[float]] = {}
        self._optimized_serials: set[str] = set()

    @property
    def ui(self) -> Any:
        """Lazily initialized UIDriver layer (selector-first, screen detection, Tier-4 error logs)."""
        if self._ui_actions is None:
            from ui_driver import UIDriver

            self._ui_actions = UIDriver(self)
        return self._ui_actions

    def get_u2_device(self, serial: str) -> Any | None:
        """Public accessor for the cached persistent uiautomator2 device."""
        return self._get_u2_device(serial)

    def _get_serial_lock(self, serial: str) -> threading.Lock:
        with self._serial_locks_guard:
            lock = self._serial_locks.get(serial)
            if lock is None:
                lock = threading.Lock()
                self._serial_locks[serial] = lock
            return lock

    def list_instances(self, only_running: bool = False) -> list[MuMuInstance]:
        if not Path(self.mumu_manager_path).exists():
            raise MuMuError(f"Không tìm thấy MuMuManager.exe tại: {self.mumu_manager_path}")

        with self._rpc_lock:
            try:
                res = _run_hidden([self.mumu_manager_path, "info", "-v", "all"], timeout=15)
            except subprocess.TimeoutExpired as exc:
                raise MuMuError("MuMuManager info bị quá thời gian (timeout)") from exc
        if res.returncode != 0:
            raise MuMuError(f"MuMuManager lỗi: {res.stderr.strip() or res.stdout.strip()}")

        try:
            raw_json = json.loads(res.stdout)
        except json.JSONDecodeError as exc:
            raise MuMuError("Không đọc được JSON từ MuMuManager info -v all") from exc

        online_adb_ports: set[int] = set()
        if Path(self.adb_path).exists():
            try:
                adb_res = _run_hidden([self.adb_path, "devices"], timeout=6)
                for line in (adb_res.stdout or "").splitlines():
                    parts = line.strip().split()
                    if len(parts) >= 2 and parts[1] == "device" and ":" in parts[0]:
                        host_p, port_s = parts[0].rsplit(":", 1)
                        if host_p == "127.0.0.1" and port_s.isdigit():
                            online_adb_ports.add(int(port_s))
            except Exception:
                pass

        instances: list[MuMuInstance] = []
        # Single instance returns dict with "index", multi returns {"0": {...}, "3": {...}}
        items = [raw_json] if "index" in raw_json else list(raw_json.values())
        for item in items:
            if not isinstance(item, dict):
                continue
            idx_str = str(item.get("index", ""))
            adb_port = int(item.get("adb_port") or 0)
            is_started = bool(item.get("is_android_started"))
            if (not is_started or adb_port == 0) and idx_str.isdigit():
                inferred_port = 16384 + 32 * int(idx_str)
                if inferred_port in online_adb_ports:
                    is_started = True
                    adb_port = inferred_port
            if only_running and not is_started:
                continue
            instances.append(
                MuMuInstance(
                    index=idx_str,
                    name=str(item.get("name", f"MuMu-{idx_str}")),
                    adb_host=str(item.get("adb_host_ip", "127.0.0.1")),
                    adb_port=adb_port,
                    is_started=is_started,
                    main_wnd=str(item.get("main_wnd", "")),
                    pid=int(item.get("pid") or 0),
                )
            )
        return sorted(instances, key=lambda x: (not x.is_started, int(x.index) if x.index.isdigit() else 999))

    def _adb(
        self,
        args: list[str],
        serial: str | None = None,
        timeout: int = 15,
        _retry: bool = True,
    ) -> str:
        if not Path(self.adb_path).exists():
            raise MuMuError(f"Không tìm thấy adb.exe tại: {self.adb_path}")
        cmd = [self.adb_path]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(args)

        def _exec() -> subprocess.CompletedProcess[str]:
            return _run_hidden(cmd, timeout=timeout)

        try:
            if serial:
                with self._get_serial_lock(serial):
                    res = _exec()
            else:
                res = _exec()
        except subprocess.TimeoutExpired as exc:
            # Retry ONCE on transient ADB timeout for short shell/input/dumpsys/connect calls
            can_retry_timeout = (
                _retry
                and serial
                and (
                    args[:1] == ["connect"]
                    or (args[:1] == ["shell"] and len(args) >= 2 and args[1].startswith(("input", "dumpsys", "wm")))
                )
            )
            if can_retry_timeout:
                with self._get_serial_lock(serial):
                    try:
                        _run_hidden([self.adb_path, "connect", serial], timeout=6)
                    except Exception:
                        pass
                time.sleep(0.25)
                return self._adb(args, serial=serial, timeout=timeout, _retry=False)
            raise MuMuError(f"ADB timeout ({timeout}s) khi chạy: {' '.join(args)}") from exc

        if res.returncode != 0:
            err_msg = (res.stderr.strip() or res.stdout.strip())
            low_err = err_msg.lower()
            # Auto-reconnect & retry ONCE on transient multi-VM ADB disconnects
            if _retry and serial and args[:1] != ["connect"] and any(h in low_err for h in self._TRANSIENT_ADB_HINTS):
                with self._get_serial_lock(serial):
                    try:
                        _run_hidden([self.adb_path, "connect", serial], timeout=8)
                    except Exception:
                        pass
                time.sleep(0.35)
                return self._adb(args, serial=serial, timeout=timeout, _retry=False)
            raise MuMuError(f"ADB lỗi ({' '.join(args)}): {err_msg}")
        return res.stdout

    def connect(self, instance: MuMuInstance) -> str:
        if not instance.is_started or not instance.adb_port:
            raise MuMuError(f"Máy ảo '{instance.name}' chưa khởi động hoặc chưa có cổng ADB.")
        out = self._adb(["connect", instance.serial])
        if "cannot connect" in out.lower() or "refused" in out.lower():
            raise MuMuError(f"Không kết nối được ADB tới {instance.serial}: {out.strip()}")
        return out.strip()

    def _get_u2_device(self, serial: str) -> Any | None:
        """
        Return a cached persistent uiautomator2 Device for `serial`.
        Connects ONCE per VM (~3.5s warmup), then serves dump/tap/swipe/app_current in 15-500ms
        with zero cold JVM spawning and zero multi-VM 'Killed' storms.
        """
        if not self.use_u2 or _u2 is None or serial in self._u2_failed:
            return None
        with self._u2_guard:
            dev = self._u2_devices.get(serial)
        if dev is not None:
            return dev

        # Ensure ADB is connected before attaching u2 server
        try:
            self._adb(["connect", serial], timeout=8)
        except Exception:
            pass

        with self._get_serial_lock(serial):
            with self._u2_guard:
                dev = self._u2_devices.get(serial)
                if dev is not None:
                    return dev
            for attempt in range(2):
                try:
                    dev = _u2.connect(serial)
                    # Enforce non-blocking u2 timings so RN transitions never stall waiting for idle
                    try:
                        dev.settings["wait_timeout"] = float(self.anti_freeze.get("u2_wait_timeout_seconds", 6.0))
                    except Exception:
                        pass
                    try:
                        dev.jsonrpc.setConfigurator(
                            {
                                "waitForIdleTimeout": 0,
                                "waitForSelectorTimeout": 0,
                                "actionAcknowledgmentTimeout": 200,
                                "scrollAcknowledgmentTimeout": 100,
                            }
                        )
                    except Exception:
                        pass
                    # Verify server responds and cache screen size
                    ws = dev.window_size()
                    if ws and len(ws) == 2 and ws[0] > 0 and ws[1] > 0:
                        self._screen_sizes[serial] = (int(ws[0]), int(ws[1]))
                    with self._u2_guard:
                        self._u2_devices[serial] = dev
                    return dev
                except Exception as exc:
                    msg = str(exc).lower()
                    if attempt == 0 and any(h in msg for h in ("already registered", "uiautomation", "broken pipe", "reset", "offline", "closed")):
                        self._kill_remote_uia_pids(serial)
                        time.sleep(0.45)
                        continue
                    break
        # Mark temporarily failed only if second attempt failed (caller can fall back to ADB dump)
        with self._u2_guard:
            self._u2_failed.add(serial)
        return None

    def _drop_u2_device(self, serial: str) -> None:
        with self._u2_guard:
            self._u2_devices.pop(serial, None)
            self._u2_failed.discard(serial)

    def close_all_u2(self) -> None:
        """Gracefully close cached uiautomator2 sessions on app exit."""
        with self._u2_guard:
            items = list(self._u2_devices.items())
            self._u2_devices.clear()
        for _serial, dev in items:
            try:
                dev.stop_uiautomator()
            except Exception:
                pass

    def _kill_remote_uia_pids(self, serial: str) -> None:
        """Kill ONLY stale uiautomator / u2 server PIDs inside Android (never touches app_process apps)."""
        try:
            res = _run_hidden([self.adb_path, "-s", serial, "shell", "ps -A"], timeout=6)
            pids: list[str] = []
            for line in (res.stdout or "").splitlines():
                low = line.lower()
                if "uiautomator" in low or "wetest" in low or "u2.jar" in low:
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        pids.append(parts[1])
            if pids:
                _run_hidden(
                    [self.adb_path, "-s", serial, "shell", f"kill -9 {' '.join(pids)}"],
                    timeout=5,
                )
        except Exception:
            pass

    def get_current_focus(self, serial: str) -> str:
        dev = self._get_u2_device(serial)
        if dev is not None:
            try:
                with self._get_serial_lock(serial):
                    cur = dev.app_current()
                pkg = (cur or {}).get("package", "")
                act = (cur or {}).get("activity", "")
                if pkg or act:
                    return f"mCurrentFocus=Window{{u2 u0 {pkg}/{act}}}"
            except Exception:
                self._drop_u2_device(serial)
        out = self._adb(["shell", "dumpsys", "window"], serial=serial)
        for line in out.splitlines():
            if "mCurrentFocus" in line:
                return line.strip()
        return ""

    def get_screen_size(self, serial: str) -> tuple[int, int]:
        """Return live internal Android (width, height) cached per VM serial (raises MuMuError if unreadable)."""
        cached = self._screen_sizes.get(serial)
        if cached:
            return cached
        dev = self._get_u2_device(serial)
        if dev is not None:
            try:
                with self._get_serial_lock(serial):
                    ws = dev.window_size()
                if ws and len(ws) == 2 and ws[0] > 0 and ws[1] > 0:
                    size = (int(ws[0]), int(ws[1]))
                    self._screen_sizes[serial] = size
                    return size
            except Exception:
                self._drop_u2_device(serial)
        try:
            out = self._adb(["shell", "wm", "size"], serial=serial, timeout=6)
            m = re.search(r"(?:Override|Physical) size:\s*(\d+)x(\d+)", out)
            if m:
                size = (int(m.group(1)), int(m.group(2)))
                self._screen_sizes[serial] = size
                return size
        except MuMuError:
            pass
        raise MuMuError(f"Không đọc được độ phân giải màn hình (wm size) của thiết bị {serial}.")

    def _cleanup_stuck_uiautomator(self, serial: str) -> None:
        """Kill any zombie uiautomator left behind after a timeout/null-root bridge hang."""
        self._drop_u2_device(serial)
        with self._get_serial_lock(serial):
            self._kill_remote_uia_pids(serial)

    def optimize_device_for_low_ram(self, serial: str, *, force: bool = False) -> bool:
        """Disable Android animations once per VM to prevent unfocused-window transition ANRs."""
        if not force and not bool(self.anti_freeze.get("disable_animations_on_connect", True)):
            return False
        if not force and serial in self._optimized_serials:
            return True
        ok = True
        for key in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
            try:
                self._adb(["shell", "settings", "put", "global", key, "0"], serial=serial, timeout=6)
            except MuMuError:
                ok = False
        if ok:
            self._optimized_serials.add(serial)
        return ok

    def get_app_pss_mb(self, serial: str, package: str = DEFAULT_VBAP_PACKAGE) -> float | None:
        """Read app TOTAL PSS memory (MB) from Android `dumpsys meminfo <package>`."""
        try:
            out = self._adb(["shell", "dumpsys", "meminfo", package], serial=serial, timeout=8)
        except MuMuError:
            return None
        m = re.search(r"TOTAL PSS:\s*(\d+)", out)
        if not m:
            m = re.search(r"^\s*TOTAL\s+(\d+)\s+", out, re.MULTILINE)
        return round(int(m.group(1)) / 1024.0, 1) if m else None

    def trim_app_memory(
        self,
        serial: str,
        package: str = DEFAULT_VBAP_PACKAGE,
        level: str = "RUNNING_LOW",
    ) -> bool:
        """Request Android memory trim for `<package>` without closing the visible screen."""
        try:
            self._adb(["shell", "am", "send-trim-memory", package, level], serial=serial, timeout=6)
            return True
        except MuMuError:
            return False

    def force_stop_and_relaunch(
        self,
        instance: MuMuInstance,
        package: str = DEFAULT_VBAP_PACKAGE,
        component: str = DEFAULT_VBAP_LAUNCHER,
        cooldown_seconds: float | None = None,
    ) -> str:
        """Cleanly force-stop a bloated/frozen app and cold-start its public launcher Activity."""
        serial = instance.serial
        wait_s = (
            float(self.anti_freeze.get("relaunch_cooldown_seconds", 1.5))
            if cooldown_seconds is None
            else max(0.0, float(cooldown_seconds))
        )
        try:
            self._adb(["shell", "am", "force-stop", package], serial=serial, timeout=8)
        except MuMuError:
            pass
        if wait_s > 0:
            time.sleep(wait_s)
        self._adb(["shell", "am", "start", "-n", component], serial=serial, timeout=10)
        return f"Đã khởi động lại {package}"

    def detect_anr_dialog(
        self,
        serial: str,
        *,
        focus_line: str | None = None,
        xml_text: str | None = None,
        read_xml: bool = True,
    ) -> bool:
        """Return True if Android's 'App isn't responding' (ANR) dialog is currently displayed."""
        fl = focus_line if focus_line is not None else ""
        if focus_line is None:
            try:
                fl = self.get_current_focus(serial)
            except Exception:
                fl = ""
        low_fl = fl.lower()
        if any(h in low_fl for h in ("application not responding", "not responding", "không phản hồi")):
            return True

        raw_xml = xml_text
        if raw_xml is None and read_xml:
            try:
                raw_xml = self.dump_ui_xml(serial, timeout=4, retries=1, compressed=True)
            except Exception:
                raw_xml = ""
        low_xml = (raw_xml or "").lower()
        return any(h in low_xml for h in ANR_HINTS)

    def _tap_anr_button(self, serial: str, button_key: str, fallback_texts: tuple[str, ...]) -> bool:
        """Tap ANR dialog button (`aerr_wait` / `aerr_close`) via direct ADB coordinates."""
        try:
            xml = self.dump_ui_xml(serial, timeout=4, retries=1, compressed=False)
        except Exception:
            return False
        root = self._parse_xml_root(xml)
        if root is None:
            return False
        target_rid = "android:id/aerr_wait" if button_key == "wait" else "android:id/aerr_close"
        low_labels = {t.lower() for t in fallback_texts}
        for node in root.iter("node"):
            rid = (node.attrib.get("resource-id") or "").strip().lower()
            txt = (node.attrib.get("text") or "").strip().lower()
            if rid == target_rid or (txt in low_labels and node.attrib.get("clickable") == "true"):
                pt = self._parse_bounds(node.attrib.get("bounds", ""))
                if pt:
                    self.adb_tap(serial, pt[0], pt[1])
                    return True
        return False

    def recover_from_anr(
        self,
        instance: MuMuInstance,
        *,
        package: str = DEFAULT_VBAP_PACKAGE,
        component: str = DEFAULT_VBAP_LAUNCHER,
        force_close: bool = False,
    ) -> str:
        """
        Staged ANR recovery:
        1) First ANR inside `anr_window_seconds`: tap 'Chờ'/'Wait' (`aerr_wait`) and wait briefly.
        2) Repeated or persistent ANR: tap 'Đóng ứng dụng'/'Close app' (`aerr_close`),
           `am force-stop <package>`, pause, and relaunch `SplashActivity`.
        """
        serial = instance.serial
        now = time.monotonic()
        win_s = max(5.0, float(self.anti_freeze.get("anr_window_seconds", 45.0)))
        wait_limit = max(0, int(self.anti_freeze.get("anr_wait_before_force_close", 1)))
        wait_cd = max(0.0, float(self.anti_freeze.get("anr_wait_cooldown_seconds", 2.5)))

        recent = [ts for ts in self._anr_history.get(serial, []) if (now - ts) <= win_s]
        self._anr_history[serial] = recent

        if not force_close and len(recent) < wait_limit:
            tapped_wait = self._tap_anr_button(serial, "wait", ("chờ", "đợi", "wait", "chờ đợi"))
            recent.append(now)
            self._anr_history[serial] = recent
            if tapped_wait:
                if wait_cd > 0:
                    time.sleep(wait_cd)
                if not self.detect_anr_dialog(serial, read_xml=False):
                    return "anr_wait_recovered"

        # Persistent or repeated ANR -> close dialog cleanly and cold-restart bloated process
        self._tap_anr_button(serial, "close", ("đóng ứng dụng", "close app", "buộc dừng"))
        self._drop_u2_device(serial)
        self.force_stop_and_relaunch(instance, package=package, component=component)
        self._anr_history.pop(serial, None)
        return "anr_force_restarted"

    def _throttle_dump(self, serial: str) -> None:
        """Space out back-to-back UI hierarchy dumps so React Native's UI thread never starves."""
        min_ms = max(0, int(self.anti_freeze.get("min_dump_interval_ms", 160)))
        if min_ms <= 0:
            return
        last = self._last_dump_ts.get(serial)
        if last is not None:
            gap = (min_ms / 1000.0) - (time.monotonic() - last)
            if gap > 0:
                time.sleep(min(0.35, gap))

    def dump_ui_xml(
        self,
        serial: str,
        timeout: int = 12,
        retries: int = 3,
        compressed: bool = False,
    ) -> str:
        """
        Fast, race-proof, self-healing UI XML dump:
        - Throttles back-to-back dumps (`min_dump_interval_ms`) to prevent React Native ANR storms.
        - Primary path: persistent uiautomator2 HTTP server (`dump_hierarchy`, ~80-500ms, full XML,
          zero cold JVM boot, rock-solid in parallel across multiple MuMu VMs!).
        - Fallback path (only if uiautomator2 is missing/unavailable): single atomic ADB shell dump
          with PID-scoped temp file and zombie cleanup.
        """
        # Primary path: persistent u2 JSON-RPC server (NEVER mix with `adb shell uiautomator dump`!)
        dev = self._get_u2_device(serial)
        if dev is not None:
            last_u2_err = ""
            for attempt in range(max(1, retries)):
                self._throttle_dump(serial)
                try:
                    with self._get_serial_lock(serial):
                        xml_str = dev.dump_hierarchy(compressed=compressed)
                    self._last_dump_ts[serial] = time.monotonic()
                    if xml_str and "<?xml" in xml_str:
                        return xml_str
                    last_u2_err = "XML rỗng từ uiautomator2"
                except Exception as exc:
                    self._last_dump_ts[serial] = time.monotonic()
                    last_u2_err = str(exc)
                    # Try reconnecting persistent u2 server once if socket/process dropped
                    if attempt == 0:
                        self._drop_u2_device(serial)
                        dev = self._get_u2_device(serial)
                        if dev is None:
                            break
                if attempt + 1 < retries:
                    time.sleep(0.15 + attempt * 0.15)
            anr_tag = ""
            try:
                if self.detect_anr_dialog(serial, read_xml=False):
                    anr_tag = " [ANR: Ứng dụng không phản hồi]"
            except Exception:
                pass
            if dev is not None:
                raise MuMuError(f"Không dump được UI hiện tại (u2): {last_u2_err}{anr_tag}")

        # Fallback path: atomic single-command ADB shell dump (used only if u2 unavailable)
        last_err = ""
        for attempt in range(max(1, retries)):
            use_compressed = compressed and not (attempt == retries - 1 and retries >= 2 and ("xml" in last_err.lower() or "rỗng" in last_err.lower()))
            flag = "--compressed " if use_compressed else ""
            shell_cmd = (
                f"f=/data/local/tmp/vbap_ui_$$.xml; "
                f"rm -f $f; "
                f"uiautomator dump {flag}$f 2>&1; "
                f"echo '___VBAP_XML___'; "
                f"[ -f $f ] && cat $f; "
                f"rm -f $f"
            )
            try:
                out = self._adb(["shell", shell_cmd], serial=serial, timeout=timeout)
            except MuMuError as exc:
                last_err = str(exc)
                if "timeout" in last_err.lower():
                    self._cleanup_stuck_uiautomator(serial)
                if attempt + 1 < retries:
                    time.sleep(0.25 + attempt * 0.2)
                continue

            msg, sep, xml_body = out.partition("___VBAP_XML___")
            xml_clean = xml_body.strip() if sep else ""
            low_msg = msg.lower()
            if "<?xml" in xml_clean and "error:" not in low_msg:
                return xml_clean

            last_err = msg.strip() or ("XML rỗng" if not xml_clean else "XML lỗi")
            if any(h in low_msg for h in ("killed", "null root", "could not get idle", "bridge")):
                self._cleanup_stuck_uiautomator(serial)
            if attempt + 1 < retries:
                time.sleep(0.25 + attempt * 0.2)

        raise MuMuError(f"Không dump được UI hiện tại: {last_err}")

    @staticmethod
    def _parse_bounds(bounds: str) -> tuple[int, int] | None:
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds or "")
        if not m:
            return None
        x1, y1, x2, y2 = map(int, m.groups())
        if x2 <= x1 or y2 <= y1:
            return None
        return (x1 + x2) // 2, (y1 + y2) // 2

    def find_input_field(self, xml_text: str, field_type: str = "phone") -> tuple[int, int, str] | None:
        """
        Find best EditText center (x, y, matched_label) on current screen.
        Branch 1: Match EditText text/content-desc/resource-id against keywords.
        Branch 2: Match a TextView label directly above an EditText.
        Branch 3: Fall back to a currently focused EditText.
        """
        xml_start = xml_text.find("<?xml")
        if xml_start != -1:
            xml_text = xml_text[xml_start:]
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return None

        # Branch 0: Exact known VBAP resource-id matches (including ViewGroup OTP container)
        if field_type == "phone":
            for node in root.iter("node"):
                rid = (node.attrib.get("resource-id") or "").strip().lower()
                if rid == "register-phone" and node.attrib.get("enabled", "true") == "true":
                    center = self._parse_bounds(node.attrib.get("bounds", ""))
                    if center:
                        return center[0], center[1], "register-phone"
        elif field_type == "otp":
            for target_rid in ("otp-input-container", "field/code"):
                for node in root.iter("node"):
                    rid = (node.attrib.get("resource-id") or "").strip().lower()
                    if rid == target_rid and node.attrib.get("enabled", "true") == "true":
                        center = self._parse_bounds(node.attrib.get("bounds", ""))
                        if center:
                            return center[0], center[1], target_rid

        keywords = PHONE_KEYWORDS if field_type == "phone" else OTP_KEYWORDS
        edit_nodes: list[ET.Element] = []
        label_nodes: list[tuple[str, tuple[int, int]]] = []

        for node in root.iter("node"):
            cls = node.attrib.get("class", "")
            enabled = node.attrib.get("enabled", "true") == "true"
            text = (node.attrib.get("text") or "").strip()
            desc = (node.attrib.get("content-desc") or "").strip()
            rid = (node.attrib.get("resource-id") or "").strip()

            if "EditText" in cls and enabled:
                edit_nodes.append(node)
                haystack = f"{text} {desc} {rid}".lower()
                if any(kw in haystack for kw in keywords):
                    center = self._parse_bounds(node.attrib.get("bounds", ""))
                    if center:
                        return center[0], center[1], text or desc or rid or "EditText"
            elif "TextView" in cls and text:
                center = self._parse_bounds(node.attrib.get("bounds", ""))
                if center and any(kw in text.lower() for kw in keywords):
                    label_nodes.append((text, center))

        # Branch 2: Nearest EditText below a matching TextView label (ratios scaled to screen height)
        th_cfg = self.ui.selectors.region("thresholds")
        _sw, sh = self._extract_xml_screen_height(xml_text)
        max_label_dy = int(
            round(
                sh
                * float(
                    th_cfg.get("label_to_otp_edit_dy_ratio", 0.325)
                    if field_type == "otp"
                    else th_cfg.get("label_to_phone_edit_dy_ratio", 0.1375)
                )
            )
        )
        for label_text, (_, ly) in label_nodes:
            best_node: tuple[int, int, int] | None = None
            for node in edit_nodes:
                center = self._parse_bounds(node.attrib.get("bounds", ""))
                if center and 0 < (center[1] - ly) < max_label_dy:
                    dist = center[1] - ly
                    if best_node is None or dist < best_node[2]:
                        best_node = (center[0], center[1], dist)
            if best_node:
                return best_node[0], best_node[1], f"Ô dưới '{label_text}'"

        # Branch 3: Currently focused EditText
        for node in edit_nodes:
            if node.attrib.get("focused") == "true":
                center = self._parse_bounds(node.attrib.get("bounds", ""))
                if center:
                    return center[0], center[1], "Ô EditText đang focus"

        # Branch 4 (OTP screens): First visible enabled EditText (sorted top-left)
        if field_type == "otp" and edit_nodes:
            row_bucket = max(10, int(round(sh * float(th_cfg.get("otp_row_bucket_ratio", 0.025)))))
            positioned: list[tuple[int, int]] = []
            for node in edit_nodes:
                center = self._parse_bounds(node.attrib.get("bounds", ""))
                if center:
                    positioned.append(center)
            if positioned:
                positioned.sort(key=lambda pt: (pt[1] // row_bucket, pt[0]))
                return positioned[0][0], positioned[0][1], "Ô OTP đầu tiên trên màn hình"

        return None

    def find_otp_boxes(self, xml_text: str, otp_len: int) -> list[tuple[int, int]]:
        """
        Detect multi-box OTP layout (e.g., 4 or 6 EditText boxes on the same horizontal row).
        Returns left-to-right centers [(x0, y0), ...] if a matching row of >= 4 boxes is found.
        """
        root = self._parse_xml_root(xml_text)
        if root is None or otp_len < 4:
            return []

        boxes: list[tuple[int, int]] = []
        for node in root.iter("node"):
            cls = node.attrib.get("class", "")
            enabled = node.attrib.get("enabled", "true") == "true"
            if "EditText" in cls and enabled:
                center = self._parse_bounds(node.attrib.get("bounds", ""))
                if center:
                    boxes.append(center)

        if len(boxes) < 4:
            return []

        # Group EditTexts by horizontal row (within 30px of y)
        rows: list[list[tuple[int, int]]] = []
        for bx, by in sorted(boxes, key=lambda p: (p[1], p[0])):
            placed = False
            for row in rows:
                if abs(row[0][1] - by) <= 30:
                    row.append((bx, by))
                    placed = True
                    break
            if not placed:
                rows.append([(bx, by)])

        for row in rows:
            if len(row) == otp_len:
                return sorted(row, key=lambda p: p[0])
        return []

    def clear_focused_input(self, serial: str) -> None:
        """Select all and delete existing text in the focused Android input."""
        # KEYCODE_MOVE_END (123) + select all via Ctrl+A or multiple DEL
        self._adb(["shell", "input", "keyevent", "123"], serial=serial)
        self._adb(
            ["shell", "input", "keyevent", "--longpress"] + ["67"] * 12,
            serial=serial,
        )

    def paste_text(
        self,
        instance: MuMuInstance,
        text: str,
        mode: str = "auto",  # "auto" | "direct"
        field_type: str = "phone",  # "phone" | "otp"
        clear_first: bool = True,
        bring_to_front: bool = False,
        copy_clipboard: bool = True,
    ) -> str:
        """
        Switch to MuMu, connect ADB, locate/focus input, and type the text.
        Optimized to batch tap + input text into a single adb shell call.
        Set copy_clipboard=False in multi-VM batches to avoid Windows clip.exe races.
        """
        self.connect(instance)
        if bring_to_front and instance.main_wnd:
            focus_mumu_window(instance.main_wnd)
            time.sleep(0.1)

        if copy_clipboard:
            copy_to_windows_clipboard(text)

        safe_text = self._escape_adb_text(text)
        tap_pt: tuple[int, int] | None = None
        needs_clear = clear_first
        branch_note = "Dán trực tiếp vào ô đang chọn (Direct)"

        if mode == "auto" and field_type == "otp":
            # Prefer exact resource-id 'otp-input-container' via quick 1-shot compressed dump.
            # If countdown timer blocks uiautomator idle state, fall back immediately to configured ratio.
            try:
                xml_text = self.dump_ui_xml(instance.serial, timeout=3, retries=1, compressed=True)
                found = self.find_input_field(xml_text, field_type="otp")
                if found:
                    x, y, label = found
                    tap_pt = (x, y)
                    branch_note = f"Tìm đúng nút [{label}] tại ({x}, {y})"
                else:
                    raise MuMuError("no otp node")
            except MuMuError:
                fb = self.ui.selectors.fallback_ratio("otp.input")
                if not fb:
                    self.ui.capture_error_artifacts(instance.serial, "otp_input_missing")
                    raise MuMuError("Không tìm thấy ô OTP và chưa cấu hình fallback_ratio cho 'otp.input'.")
                tap_pt = self.ui.ratio_to_point(instance.serial, fb[0], fb[1])
                branch_note = f"Dán OTP nhanh vào otp-input-container {tap_pt} [ratio {fb[0]:.4f},{fb[1]:.4f}]"
        elif mode == "auto":
            xml_text = self.dump_ui_xml(instance.serial, timeout=10, retries=3, compressed=True)
            found = self.find_input_field(xml_text, field_type=field_type)
            if not found:
                raise MuMuError(f"Không tìm thấy ô nhập '{field_type}' (register-phone) trên màn hình hiện tại.")
            x, y, label = found
            tap_pt = (x, y)
            if field_type == "phone":
                node_info = self._find_node_by_resource_id(xml_text, "register-phone")
                if node_info and node_info[1].lower().startswith("nhập số"):
                    needs_clear = False
            branch_note = f"Tìm đúng ô [{label}] tại ({x}, {y})"

        # Execute tap, clear, and input as SHORT separate ADB calls (avoids MuMu 12 chained-shell 15s stalls!)
        if tap_pt is not None:
            self.adb_tap(instance.serial, tap_pt[0], tap_pt[1])
            time.sleep(0.18)
        if needs_clear:
            self.clear_focused_input(instance.serial)
            time.sleep(0.08)
        # For OTP digits, use hardware numeric keyevents (KEYCODE_0=7 .. KEYCODE_9=16)
        # to bypass SogouIME composition and guarantee ReactEditText receives every digit.
        if field_type == "otp" and re.fullmatch(r"\d{4,8}", text.strip()):
            keycodes = [str(7 + int(d)) for d in text.strip()]
            self._adb(["shell", "input", "keyevent"] + keycodes, serial=instance.serial, timeout=8)
        else:
            self._adb(["shell", "input", "text", safe_text], serial=instance.serial, timeout=8)
        return branch_note

    def is_keyboard_shown(self, serial: str) -> bool:
        try:
            out = self._adb(["shell", "dumpsys", "input_method"], serial=serial, timeout=10)
            return "mInputShown=true" in out
        except MuMuError:
            return False

    def hide_keyboard_if_shown(self, serial: str) -> bool:
        if self.is_keyboard_shown(serial):
            self._adb(["shell", "input", "keyevent", "111"], serial=serial)  # ESC / hide IME
            time.sleep(0.25)
            if self.is_keyboard_shown(serial):
                self._adb(["shell", "input", "keyevent", "4"], serial=serial)  # BACK
                time.sleep(0.25)
            return True
        return False

    def find_button_by_text(
        self,
        xml_text: str,
        button_texts: tuple[str, ...],
        prefer_bottom: bool = True,
        min_y: int = 0,
    ) -> tuple[int, int, str] | None:
        """Find a button/TextView matching any text in button_texts."""
        xml_start = xml_text.find("<?xml")
        if xml_start != -1:
            xml_text = xml_text[xml_start:]
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return None

        targets = tuple(t.strip().lower() for t in button_texts)
        candidates: list[tuple[int, int, str]] = []
        for node in root.iter("node"):
            text = (node.attrib.get("text") or "").strip()
            desc = (node.attrib.get("content-desc") or "").strip()
            enabled = node.attrib.get("enabled", "true") == "true"
            if not enabled:
                continue
            low_text = text.lower()
            low_desc = desc.lower()
            if low_text in targets or low_desc in targets:
                center = self._parse_bounds(node.attrib.get("bounds", ""))
                if center and center[1] >= min_y:
                    candidates.append((center[0], center[1], text or desc))

        if not candidates:
            return None
        candidates.sort(key=lambda c: c[1], reverse=prefer_bottom)
        return candidates[0]

    def tap_button(
        self,
        instance: MuMuInstance,
        button_texts: tuple[str, ...] = ("Đăng ký",),
        hide_keyboard: bool = True,
        min_y: int = 0,
        min_y_ratio: float | None = None,
    ) -> str | None:
        """Locate and tap a button on screen using live XML / screen-ratio threshold."""
        self.connect(instance)
        if hide_keyboard:
            self.hide_keyboard_if_shown(instance.serial)
        effective_min_y = min_y
        if min_y_ratio is not None:
            _w, h = self.get_screen_size(instance.serial)
            effective_min_y = int(round(h * float(min_y_ratio)))
        xml_text = self.dump_ui_xml(instance.serial)
        found = self.find_button_by_text(xml_text, button_texts, prefer_bottom=True, min_y=effective_min_y)
        if not found:
            return None
        x, y, label = found
        self._adb(["shell", "input", "tap", str(x), str(y)], serial=instance.serial)
        return f"Đã bấm nút [{label}] tại ({x}, {y})"

    @staticmethod
    def _parse_xml_root(xml_text: str) -> ET.Element | None:
        xml_start = xml_text.find("<?xml")
        if xml_start != -1:
            xml_text = xml_text[xml_start:]
        try:
            return ET.fromstring(xml_text)
        except ET.ParseError:
            return None

    @staticmethod
    def _parse_rect(bounds: str) -> tuple[int, int, int, int] | None:
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds or "")
        if not m:
            return None
        x1, y1, x2, y2 = map(int, m.groups())
        if x2 <= x1 or y2 <= y1:
            return None
        return x1, y1, x2, y2

    @staticmethod
    def _escape_adb_text(text: str) -> str:
        # Escape shell metacharacters for `adb shell input text`
        escaped = text.replace("\\", "\\\\")
        for ch in ('"', "'", " ", "&", "|", ";", "(", ")", "<", ">", "$", "`", "!", "*", "?"):
            if ch == " ":
                escaped = escaped.replace(" ", "%s")
            else:
                escaped = escaped.replace(ch, f"\\{ch}")
        return escaped

    @staticmethod
    def _extract_xml_screen_height(xml_text: str) -> tuple[int, int]:
        """Derive live `(width, height)` from root container bounds inside UI XML."""
        root = MuMuController._parse_xml_root(xml_text)
        max_w, max_h = 0, 0
        if root is not None:
            for node in root.iter("node"):
                rect = MuMuController._parse_rect(node.attrib.get("bounds", ""))
                if rect:
                    if rect[2] > max_w:
                        max_w = rect[2]
                    if rect[3] > max_h:
                        max_h = rect[3]
        if max_w > 0 and max_h > 0:
            return max_w, max_h
        raise MuMuError("Không xác định được kích thước màn hình từ XML.")

    def _find_node_by_resource_id(self, xml_text: str, resource_id: str) -> tuple[tuple[int, int, int, int], str] | None:
        root = self._parse_xml_root(xml_text)
        if root is None:
            return None
        target = resource_id.strip().lower()
        for node in root.iter("node"):
            rid = (node.attrib.get("resource-id") or "").strip().lower()
            if rid == target:
                rect = self._parse_rect(node.attrib.get("bounds", ""))
                if rect:
                    return rect, (node.attrib.get("text") or "").strip()
        return None

    def _scroll_dob_column(self, serial: str, col_x: int, target_num: int, parser_fn, max_steps: int = 24) -> bool:
        """Scroll a VBAP wheel picker column using live `wm size` ratios until target_num is centered."""
        screen_w, screen_h = self.get_screen_size(serial)
        dob_cfg = self.ui.selectors.region("dob_picker")
        center_y = int(round(screen_h * float(dob_cfg.get("center_y_ratio", 0.8469))))
        col_tol = int(round(screen_w * float(dob_cfg.get("col_tolerance_ratio", 0.1444))))
        min_item_y = int(round(screen_h * float(dob_cfg.get("min_y_ratio", 0.6875))))
        step_px = max(24, int(round(screen_h * float(dob_cfg.get("step_px_ratio", 0.045)))))
        y_clamp_lo = int(round(screen_h * 0.70))
        y_clamp_hi = int(round(screen_h * 0.9875))
        up_start = int(round(screen_h * float(dob_cfg.get("swipe_up_start_ratio", 0.9625))))
        up_end = int(round(screen_h * float(dob_cfg.get("swipe_up_end_ratio", 0.65))))
        dn_start = int(round(screen_h * float(dob_cfg.get("swipe_down_start_ratio", 0.675))))
        dn_end = int(round(screen_h * float(dob_cfg.get("swipe_down_end_ratio", 0.975))))

        for _ in range(max_steps):
            xml_text = self.dump_ui_xml(serial)
            root = self._parse_xml_root(xml_text)
            if root is None:
                return False

            col_items: list[tuple[int, int, int]] = []  # (num_val, cy, dist_to_center)
            for node in root.iter("node"):
                txt = (node.attrib.get("text") or "").strip()
                rect = self._parse_rect(node.attrib.get("bounds", ""))
                if not txt or not rect:
                    continue
                x1, y1, x2, y2 = rect
                cx = (x1 + x2) // 2
                cy = (y1 + y2) // 2
                if abs(cx - col_x) > col_tol or cy < min_item_y:
                    continue
                val = parser_fn(txt)
                if val is not None:
                    col_items.append((val, cy, abs(cy - center_y)))

            if not col_items:
                return False

            col_items.sort(key=lambda item: item[2])
            current_val, _cur_y, cur_dist = col_items[0]
            if current_val == target_num and cur_dist <= max(18, step_px // 2):
                return True

            visible_target = next((it for it in col_items if it[0] == target_num), None)
            if visible_target:
                _, ty, _ = visible_target
                dy = center_y - ty
                start_y = max(y_clamp_lo, min(y_clamp_hi - 20, ty))
                end_y = max(min_item_y, min(y_clamp_hi, start_y + dy))
                self.adb_swipe(serial, col_x, start_y, col_x, end_y, 260)
                time.sleep(0.25)
                continue

            diff = target_num - current_val
            if diff > 0:
                if diff >= 15:
                    self.adb_swipe(serial, col_x, up_start, col_x, up_end, 140)
                elif diff >= 5:
                    self.adb_swipe(serial, col_x, int(round(screen_h * 0.95)), col_x, int(round(screen_h * 0.725)), 220)
                else:
                    dist = min(int(round(screen_h * 0.20)), diff * step_px)
                    s_y = int(round(screen_h * 0.925))
                    self.adb_swipe(serial, col_x, s_y, col_x, s_y - dist, 260)
            else:
                adiff = abs(diff)
                if adiff >= 15:
                    self.adb_swipe(serial, col_x, dn_start, col_x, dn_end, 140)
                elif adiff >= 5:
                    self.adb_swipe(serial, col_x, int(round(screen_h * 0.725)), col_x, int(round(screen_h * 0.95)), 220)
                else:
                    dist = min(int(round(screen_h * 0.20)), adiff * step_px)
                    s_y = int(round(screen_h * 0.7625))
                    self.adb_swipe(serial, col_x, s_y, col_x, s_y + dist, 260)
            time.sleep(0.3)
        return False

    def select_dob_wheel(self, serial: str, xml_text: str, dob_str: str) -> str:
        """Select DD/MM/YYYY in VBAP's custom 'Chọn ngày sinh' wheel picker."""
        m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", dob_str.strip())
        if not m:
            return f"Ngày sinh '{dob_str}' sai định dạng DD/MM/YYYY"
        day, month, year = map(int, m.groups())
        screen_w, screen_h = self.get_screen_size(serial)
        dob_cfg = self.ui.selectors.region("dob_picker")

        found = self._find_node_by_resource_id(xml_text, "register-dob")
        if not found:
            return "Không thấy ô register-dob"
        (x1, y1, x2, y2), current_dob = found
        if current_dob == f"{day:02d}/{month:02d}/{year:04d}":
            return f"Ngày sinh đã đúng ({current_dob})"

        # Tap calendar icon on the right side of register-dob (relative to live width)
        icon_x = min(int(round(screen_w * 0.955)), x2 + int(round(screen_w * 0.036)))
        icon_y = (y1 + y2) // 2
        self.adb_tap(serial, icon_x, icon_y)
        time.sleep(0.45)

        def parse_day(t: str) -> int | None:
            return int(t) if re.fullmatch(r"\d{2}", t) and 1 <= int(t) <= 31 else None

        def parse_month(t: str) -> int | None:
            mm = re.fullmatch(r"Tháng\s+(\d{1,2})", t, re.I)
            return int(mm.group(1)) if mm else None

        def parse_year(t: str) -> int | None:
            return int(t) if re.fullmatch(r"(19|20)\d{2}", t) else None

        self._scroll_dob_column(serial, col_x=int(round(screen_w * float(dob_cfg.get("day_x_ratio", 0.1356)))), target_num=day, parser_fn=parse_day)
        self._scroll_dob_column(serial, col_x=int(round(screen_w * float(dob_cfg.get("month_x_ratio", 0.4833)))), target_num=month, parser_fn=parse_month)
        self._scroll_dob_column(serial, col_x=int(round(screen_w * float(dob_cfg.get("year_x_ratio", 0.8478)))), target_num=year, parser_fn=parse_year)

        picker_xml = self.dump_ui_xml(serial)
        done_btn = self.find_button_by_text(picker_xml, ("Xong", "OK", "Xác nhận"), prefer_bottom=False, min_y=int(round(screen_h * 0.45)))
        if done_btn:
            self.adb_tap(serial, done_btn[0], done_btn[1])
            time.sleep(0.25)
            return f"Đã chọn ngày sinh {day:02d}/{month:02d}/{year:04d}"
        return "Đã cuộn ngày sinh nhưng không thấy nút Xong"

    def _detect_year_column_x(self, picker_xml: str, screen_w: int, screen_h: int | None = None) -> int:
        """Detect center X of the Year column inside 'Chọn ngày sinh' modal from live XML."""
        dob_cfg = self.ui.selectors.region("dob_picker")
        min_y = int(round(screen_h * float(dob_cfg.get("year_min_y_ratio", 0.55)))) if screen_h else 0
        min_x_r = float(dob_cfg.get("year_min_x_ratio", 0.6))
        root = self._parse_xml_root(picker_xml)
        if root is not None:
            xs: list[int] = []
            for node in root.iter("node"):
                txt = (node.attrib.get("text") or "").strip()
                if not re.fullmatch(r"(19|20)\d{2}", txt):
                    continue
                rect = self._parse_rect(node.attrib.get("bounds", ""))
                if not rect:
                    continue
                cx = (rect[0] + rect[2]) // 2
                cy = (rect[1] + rect[3]) // 2
                if cy >= min_y and cx >= screen_w * min_x_r:
                    xs.append(cx)
            if xs:
                xs.sort()
                return xs[len(xs) // 2]
        return int(round(screen_w * float(dob_cfg.get("year_x_ratio", 0.8478))))

    def select_dob_fast_under_year(self, serial: str, xml_text: str | None = None, max_year: int = 2005) -> str:
        """
        Reliable selector-driven DOB picker (<2006):
        - Handles DatePicker ALREADY open cleanly (never crashes looking for hidden register-dob).
        - Taps the exact calendar icon right between `register-dob` and its clickable outer ViewGroup.
        - Polls every 0.15s for 'Xong' button (via fast u2 dump) instead of double-tapping a slow modal!
        - Detects Year column X and drag Y-span directly from live picker XML bounds.
        - Verifies `register-dob` updated to year <= max_year; raises MuMuError if not.
        """
        screen_w, screen_h = self.get_screen_size(serial)

        def _wait_picker_done(wait_s: float = 3.0) -> tuple[str, tuple[int, int, str] | None]:
            deadline = time.monotonic() + wait_s
            max_polls = max(4, int(wait_s / 0.15) + 8)
            polls = 0
            last_xml = ""
            while time.monotonic() < deadline and polls < max_polls:
                polls += 1
                last_xml = self.dump_ui_xml(serial)
                btn = self.find_button_by_text(
                    last_xml,
                    ("Xong", "OK", "Xác nhận"),
                    prefer_bottom=False,
                    min_y=int(screen_h * 0.45),
                )
                if btn:
                    return last_xml, btn
                time.sleep(0.15)
            return last_xml, None

        def _detect_year_drag_span(p_xml: str) -> tuple[int, int, int]:
            """Return (year_x, y_start, y_end) derived directly from visible 19xx/20xx wheel items."""
            year_x = self._detect_year_column_x(p_xml, screen_w)
            root = self._parse_xml_root(p_xml)
            ys: list[int] = []
            if root is not None:
                for node in root.iter("node"):
                    txt = (node.attrib.get("text") or "").strip()
                    if not re.fullmatch(r"(19|20)\d{2}", txt):
                        continue
                    rect = self._parse_rect(node.attrib.get("bounds", ""))
                    if not rect:
                        continue
                    cx = (rect[0] + rect[2]) // 2
                    cy = (rect[1] + rect[3]) // 2
                    if cy >= int(screen_h * 0.55) and abs(cx - year_x) <= 100:
                        ys.append(cy)
            if len(ys) >= 2:
                return year_x, min(ys) + 10, max(ys) - 10
            return year_x, int(screen_h * 0.69), int(screen_h * 0.96)

        last_seen = ""
        for attempt in range(3):
            live_xml = self.dump_ui_xml(serial) if (attempt > 0 or not xml_text) else xml_text
            # Check if 'Chọn ngày sinh' modal is ALREADY open on screen
            done_btn = self.find_button_by_text(
                live_xml,
                ("Xong", "OK", "Xác nhận"),
                prefer_bottom=False,
                min_y=int(screen_h * 0.45),
            )
            picker_xml = live_xml if done_btn else ""

            if not done_btn:
                found = self._find_node_by_resource_id(live_xml, "register-dob")
                if not found:
                    live_xml = self.dump_ui_xml(serial)
                    done_btn = self.find_button_by_text(
                        live_xml,
                        ("Xong", "OK", "Xác nhận"),
                        prefer_bottom=False,
                        min_y=int(screen_h * 0.45),
                    )
                    if done_btn:
                        picker_xml = live_xml
                    else:
                        found = self._find_node_by_resource_id(live_xml, "register-dob")
                if not done_btn:
                    if not found:
                        raise MuMuError("Không thấy ô 'register-dob' trên màn hình Đăng ký.")
                    (x1, y1, x2, y2), current_dob = found
                    last_seen = current_dob
                    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", current_dob.strip())
                    cur_year = int(m.group(3)) if m else None
                    if cur_year is not None and 1950 <= cur_year <= max_year:
                        return f"Ngày sinh OK ({current_dob})"

                    # Find exact calendar icon right between register-dob x2 and outer clickable ViewGroup edge
                    th_cfg = self.ui.selectors.region("thresholds")
                    edge_margin = int(round(screen_w * float(th_cfg.get("dob_edge_margin_ratio", 0.0222))))
                    outer_fb = int(round(screen_w * float(th_cfg.get("dob_outer_fallback_ratio", 0.0711))))
                    icon_off = int(round(screen_w * float(th_cfg.get("dob_icon_offset_ratio", 0.0356))))
                    max_row_h = int(round(screen_h * float(th_cfg.get("dob_row_max_h_ratio", 0.1125))))
                    outer_x2 = min(screen_w - edge_margin, x2 + outer_fb)
                    root = self._parse_xml_root(live_xml)
                    if root is not None:
                        for node in root.iter("node"):
                            if node.attrib.get("clickable") != "true":
                                continue
                            if "EditText" in node.attrib.get("class", ""):
                                continue
                            rect = self._parse_rect(node.attrib.get("bounds", ""))
                            if not rect:
                                continue
                            ox1, oy1, ox2, oy2 = rect
                            if ox1 <= x1 + 4 and oy1 <= y1 + 4 and oy2 >= y2 - 4 and ox2 > x2 + edge_margin and (oy2 - oy1) <= max_row_h:
                                outer_x2 = ox2
                                break
                    tap_x = (x2 + outer_x2) // 2
                    tap_y = (y1 + y2) // 2

                    self.adb_tap(serial, tap_x, tap_y)
                    picker_xml, done_btn = _wait_picker_done(wait_s=3.0)
                    if not done_btn:
                        # Single retry on slight offset left inside calendar icon region
                        self.adb_tap(serial, min(screen_w - edge_margin, x2 + icon_off), tap_y)
                        picker_xml, done_btn = _wait_picker_done(wait_s=2.5)
                    if not done_btn:
                        raise MuMuError("Không mở được bảng chọn ngày sinh ('Xong') từ ô register-dob.")

            year_x, y_start, y_end = _detect_year_drag_span(picker_xml)
            drag_count = 2 + (1 if attempt > 0 else 0)
            for _ in range(drag_count):
                self.adb_swipe(serial, year_x, y_start, year_x, y_end, 340)
                time.sleep(0.35)
            time.sleep(0.45)

            # Re-read live 'Xong' button right before tapping
            picker_xml_after = self.dump_ui_xml(serial)
            done_btn_after = self.find_button_by_text(
                picker_xml_after,
                ("Xong", "OK", "Xác nhận"),
                prefer_bottom=False,
                min_y=int(screen_h * 0.45),
            ) or done_btn
            self.adb_tap(serial, done_btn_after[0], done_btn_after[1])

            # Poll until register-dob reflects selected year <= max_year
            deadline = time.monotonic() + 2.5
            max_polls = 16
            polls = 0
            while time.monotonic() < deadline and polls < max_polls:
                polls += 1
                time.sleep(0.25)
                check_xml = self.dump_ui_xml(serial)
                after = self._find_node_by_resource_id(check_xml, "register-dob")
                if after:
                    after_val = after[1].strip()
                    last_seen = after_val
                    m_after = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", after_val)
                    if m_after and 1950 <= int(m_after.group(3)) <= max_year:
                        return f"Ngày sinh OK ({after_val})"
                    break
        raise MuMuError(f"Không chỉnh được năm sinh <= {max_year} (đang hiển thị: {last_seen!r}).")

    def fill_register_profile(
        self,
        instance: MuMuInstance,
        fullname: str,
        dob: str,
        password: str,
    ) -> str:
        """
        Fast & reliable auto-fill for VBAP RegisterScreen:
        1) Fill Name + Password + Confirm Password FIRST (no DatePicker modal closing to swallow taps).
        2) Hide keyboard once -> Fast Year-only DOB (<2006) -> Wait 0.45s for modal close.
        """
        self.connect(instance)
        focus = self.get_current_focus(instance.serial)
        if focus and "RegisterScreen" not in focus:
            raise MuMuError(f"Máy ảo chưa ở màn hình Đăng ký (đang ở: {focus.split('/')[-1].rstrip('}')}).")
        xml_text = self.dump_ui_xml(instance.serial)

        done_parts: list[str] = []

        # 1. Fill Name + Password + Confirm Password as SHORT individual ADB calls
        # (prevents giant chained shell strings from hitting MuMu 12 / IME timeouts on 8GB RAM hosts)
        placeholders = {
            "register-fullname": "nhập họ và tên",
            "register-password": "nhập mật khẩu",
            "register-confirm-password": "nhập lại mật khẩu",
        }
        field_plan = [
            ("register-fullname", fullname, f"Tên={fullname}"),
            ("register-password", password, "MK=OK"),
            ("register-confirm-password", password, "Xác nhận MK=OK"),
        ]
        typed_any = False
        for rid, val, label in field_plan:
            if not val:
                continue
            node_info = self._find_node_by_resource_id(xml_text, rid)
            if not node_info:
                continue
            (x1, y1, x2, y2), cur_text = node_info
            if rid == "register-fullname" and cur_text == val:
                done_parts.append(f"{label} (giữ)")
                continue
            if rid in ("register-password", "register-confirm-password") and cur_text and set(cur_text) <= {"•", "*"} and len(cur_text) == len(val):
                done_parts.append(f"{label} (giữ)")
                continue
            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
            is_empty = (not cur_text) or (cur_text.strip().lower() == placeholders.get(rid, ""))
            self.adb_tap(instance.serial, cx, cy)
            time.sleep(0.16)
            if not is_empty:
                self.clear_focused_input(instance.serial)
                time.sleep(0.08)
            self._adb(["shell", "input", "text", self._escape_adb_text(val)], serial=instance.serial, timeout=8)
            time.sleep(0.12)
            typed_any = True
            done_parts.append(label)

        if typed_any:
            self._adb(["shell", "input", "keyevent", "111"], serial=instance.serial, timeout=6)
            time.sleep(0.2)

        # 2. Fast DOB (<2006) AFTER text fields using FRESH live XML (never stale pre-fill bounds)
        if dob:
            dob_note = self.select_dob_fast_under_year(instance.serial, xml_text=None, max_year=2005)
            done_parts.append(dob_note)

        return " | ".join(done_parts) if done_parts else "Không điền trường nào"

    # --- Fast UI touch helpers (direct ADB shell bypasses u2 10s waitForIdle stall on RN/MuMu 12) ---
    def adb_tap(self, serial: str, x: int, y: int) -> None:
        self._adb(["shell", "input", "tap", str(int(x)), str(int(y))], serial=serial)

    def adb_swipe(self, serial: str, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 250) -> None:
        self._adb(
            [
                "shell",
                "input",
                "swipe",
                str(int(x1)),
                str(int(y1)),
                str(int(x2)),
                str(int(y2)),
                str(max(40, int(duration_ms))),
            ],
            serial=serial,
        )

    def adb_backspaces(self, serial: str, count: int = 1) -> None:
        if count <= 0:
            return
        keys = ["67"] * min(count, 40)
        self._adb(["shell", "input", "keyevent"] + keys, serial=serial)

    def input_unicode_text(self, instance: MuMuInstance, text: str) -> None:
        """
        Inject Unicode / Vietnamese / multi-line text safely with bounded <=8s tiers:
        1) MuMuManager `input_text` RPC (only when RPC responds ok within 6s).
        2) ADBKeyboard Base64 broadcast (`com.android.adbkeyboard/.AdbIME` or bundled `com.github.uiautomator/.AdbKeyboard`).
        3) uiautomator2 `set_clipboard(text)` + `KEYCODE_PASTE` (279) or `d(focused=True).set_text(text)`.
        4) Plain ASCII `adb shell input text` ONLY when `text` is single-line pure ASCII.
        """
        if not text:
            return
        serial = instance.serial

        # Fast path for pure single-line ASCII
        if text.isascii() and "\n" not in text and "\r" not in text:
            self._adb(["shell", "input", "text", self._escape_adb_text(text)], serial=serial, timeout=8)
            return

        # Tier A: MuMuManager RPC (fast single attempt <= 6s; skips immediately on -201 headless mode)
        if Path(self.mumu_manager_path).exists() and str(instance.index) != "":
            cmd = [
                self.mumu_manager_path,
                "control",
                "-v",
                str(instance.index),
                "tool",
                "cmd",
                "--cmd",
                "input_text",
                "--text",
                text,
            ]
            with self._rpc_lock:
                try:
                    res = _run_hidden(cmd, timeout=6)
                    if res.returncode == 0 and '"errcode"' not in (res.stdout or ""):
                        return
                except subprocess.TimeoutExpired:
                    pass

        # Tier B: ADBKeyboard Base64 broadcast (<= 6s)
        b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
        try:
            ime_out = self._adb(["shell", "ime", "list", "-a"], serial=serial, timeout=5)
            if "com.android.adbkeyboard/.AdbIME" in ime_out:
                self._adb(["shell", "ime", "enable", "com.android.adbkeyboard/.AdbIME"], serial=serial, timeout=5)
                self._adb(["shell", "ime", "set", "com.android.adbkeyboard/.AdbIME"], serial=serial, timeout=5)
                b_out = self._adb(
                    ["shell", "am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", b64],
                    serial=serial,
                    timeout=6,
                )
                if "result=-1" in b_out or "Broadcast completed" in b_out:
                    return
            elif "com.github.uiautomator/.AdbKeyboard" in ime_out:
                self._adb(["shell", "ime", "enable", "com.github.uiautomator/.AdbKeyboard"], serial=serial, timeout=5)
                self._adb(["shell", "ime", "set", "com.github.uiautomator/.AdbKeyboard"], serial=serial, timeout=5)
                b_out = self._adb(
                    ["shell", "am", "broadcast", "-a", "ADB_KEYBOARD_INPUT_TEXT", "--es", "text", b64],
                    serial=serial,
                    timeout=6,
                )
                if "result=-1" in b_out:
                    return
        except MuMuError:
            pass

        # Tier C: uiautomator2 clipboard + KEYCODE_PASTE (279) or focused set_text
        dev = self.get_u2_device(serial)
        if dev is not None:
            try:
                with self._get_serial_lock(serial):
                    dev.set_clipboard(text)
                time.sleep(0.25)
                self._adb(["shell", "input", "keyevent", "279"], serial=serial, timeout=6)
                return
            except Exception:
                try:
                    with self._get_serial_lock(serial):
                        dev(focused=True).set_text(text)
                    return
                except Exception:
                    pass

        raise MuMuError("Không thể nhập nội dung Unicode/nhiều dòng vào máy ảo (mọi phương thức IME/Clipboard đều thất bại).")

    def ensure_register_screen_for_retry(
        self,
        instance: MuMuInstance,
        fullname: str = "",
        dob: str = "",
        password: str = "",
    ) -> None:
        """
        Navigate cleanly back from the OTP countdown screen to RegisterScreen BEFORE renting
        a replacement number (prevents paying for a second number while stuck on VerifyOtp).
        Re-fills any cleared profile fields when returning.
        """
        self.connect(instance)
        serial = instance.serial
        for _ in range(4):
            focus = self.get_current_focus(serial)
            on_otp = False
            try:
                xml_text = self.dump_ui_xml(serial, timeout=4, retries=1, compressed=True)
                low_xml = xml_text.lower()
                has_phone = "register-phone" in low_xml
                on_otp = (
                    "otp-input-container" in low_xml
                    or "nhập mã xác minh" in low_xml
                )
                if has_phone and not on_otp:
                    # Re-fill only if fields were wiped when backing out of OTP screen
                    if fullname or dob or password:
                        fn_info = self._find_node_by_resource_id(xml_text, "register-fullname")
                        dob_info = self._find_node_by_resource_id(xml_text, "register-dob")
                        need_refill = False
                        if fullname and fn_info and fn_info[1].strip().lower() in ("", "nhập họ và tên"):
                            need_refill = True
                        if dob and dob_info and not re.match(r"^\d{1,2}/\d{1,2}/\d{4}$", dob_info[1].strip()):
                            need_refill = True
                        if need_refill:
                            self.fill_register_profile(instance, fullname=fullname, dob=dob, password=password)
                    return
            except MuMuError:
                pass

            if on_otp or (focus and ("VerifyOtp" in focus or "RegisterScreen" in focus)):
                # Prefer top-left Back icon inside UI; fall back to keyevent 4
                try:
                    w, h = self.get_screen_size(serial)
                    dev = self.get_u2_device(serial)
                    if dev is not None:
                        xml_full = self.dump_ui_xml(serial, timeout=4, retries=1, compressed=False)
                        root = self._parse_xml_root(xml_full)
                        back_pt: tuple[int, int] | None = None
                        if root is not None:
                            for node in root.iter("node"):
                                if node.attrib.get("clickable") != "true":
                                    continue
                                rect = self._parse_rect(node.attrib.get("bounds", ""))
                                if not rect:
                                    continue
                                cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
                                if cx <= int(round(w * 0.22)) and cy <= int(round(h * 0.14)):
                                    back_pt = (cx, cy)
                                    break
                        if back_pt is not None:
                            self.adb_tap(serial, back_pt[0], back_pt[1])
                        else:
                            self._adb(["shell", "input", "keyevent", "4"], serial=serial, timeout=6)
                    else:
                        self._adb(["shell", "input", "keyevent", "4"], serial=serial, timeout=6)
                except MuMuError:
                    self._adb(["shell", "input", "keyevent", "4"], serial=serial, timeout=6)
                time.sleep(0.6)
                continue
            time.sleep(0.4)

        raise MuMuError("Không quay lại được màn hình Đăng ký (register-phone) để thử số mới — hủy thuê số tránh tốn tiền.")

    def check_phone_already_registered(
        self,
        instance: MuMuInstance,
        timeout_seconds: float = 3.5,
        poll_interval: float = 0.35,
    ) -> str | None:
        """
        Inspect screen right after tapping 'Đăng ký' to detect duplicate-phone warnings.
        Returns matched reason string if phone is already registered, or None otherwise.
        Exits early as soon as OTP screen appears or activity leaves RegisterScreen.
        """
        duplicate_hints = (
            "số điện thoại đã tồn tại",
            "so dien thoai da ton tai",
            "số điện thoại đã được đăng ký",
            "so dien thoai da duoc dang ky",
            "đã được đăng ký",
            "da duoc dang ky",
            "số đã đăng ký",
            "tài khoản đã tồn tại",
            "tai khoan da ton tai",
            "sđt đã tồn tại",
            "already exists",
            "already registered",
            "phone has already been taken",
        )
        wait_s = max(0.5, float(timeout_seconds))
        step_poll = max(0.1, float(poll_interval))
        deadline = time.monotonic() + wait_s
        max_polls = max(3, int(wait_s / step_poll) + 8)
        polls = 0
        while time.monotonic() < deadline and polls < max_polls:
            polls += 1
            try:
                focus = self.get_current_focus(instance.serial)
                if focus and "RegisterScreen" not in focus:
                    return None
                xml_text = self.dump_ui_xml(instance.serial, timeout=3, retries=1, compressed=True)
                low_xml = xml_text.lower()
                if "otp-input-container" in low_xml or "nhập mã xác minh" in low_xml:
                    return None
                for hint in duplicate_hints:
                    if hint in low_xml:
                        return f"App báo: '{hint}'"
            except (MuMuError, subprocess.TimeoutExpired):
                pass
            time.sleep(poll_interval)
        return None

    def wait_until_otp_confirmed(
        self,
        instance: MuMuInstance,
        timeout_seconds: float = 18.0,
        poll_interval: float = 1.0,
        stop_check=None,
    ) -> tuple[bool, str]:
        """
        Verify that the app has transitioned away from the 'Nhập mã xác minh' OTP screen
        (indicating OTP verification succeeded). Uses fast focus check + short XML timeout.
        """
        wait_s = max(0.5, float(timeout_seconds))
        step_poll = max(0.1, float(poll_interval))
        deadline = time.monotonic() + wait_s
        max_polls = max(3, int(wait_s / step_poll) + 8)
        polls = 0
        while time.monotonic() < deadline and polls < max_polls:
            polls += 1
            if stop_check and stop_check():
                return False, "Đã dừng chờ xác nhận OTP"
            try:
                focus = self.get_current_focus(instance.serial)
                # If activity already left RegisterScreen (e.g. moved to Main/Home/EditProfile)
                if focus and "RegisterScreen" not in focus and "VerifyOtp" not in focus:
                    return True, f"Đã qua màn hình OTP ({focus.split('/')[-1].rstrip('}')})"

                xml_text = self.dump_ui_xml(instance.serial, timeout=4, retries=1, compressed=True)
                still_on_otp = (
                    "otp-input-container" in xml_text
                    or "Nhập mã xác minh" in xml_text
                )
                if not still_on_otp:
                    return True, "Đã xác nhận OTP thành công (rời màn hình OTP)"
            except (MuMuError, subprocess.TimeoutExpired):
                pass
            time.sleep(poll_interval)
        return False, "Hết thời gian chờ chuyển màn hình sau OTP"

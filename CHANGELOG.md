# Changelog

All notable changes to this project are automatically versioned and security-verified by **GitHub Vault Guard**.

## [v1.18.1] — 2026-12-25 16:31:44
- **Release**: `v1.18.1 — Fix-paste-3-tang-adbkeyboard-state-machine (2026-12-25)`
- **Level / Type**: `PATCH` / `fix` (from `v1.18.0`)
- **Summary**: Fix paste 3 tang ADBKeyboard, State Machine tha 1 lan 20 bap + 2 reload + REDO_MISSIONS, khoa cung dang xuat va Global Watchdog
- **Diff Stat**: `15 files changed, 1823 insertions(+), 444 deletions(-)`
- **Key Files**:
- + `config/settings.json` (added)
- + `tests/test_paste_and_corn_state_machine.py` (added)
- ~ `cli.py` (modified)
- ~ `config.py` (modified)
- ~ `config/recovery.json` (modified)
- ~ `config/selectors.json` (modified)
- ~ `core/ui_actions.py` (modified)
- ~ `hupsms_client.py` (modified)
- ~ `macro_runner.py` (modified)
- ~ `mmor_player.py` (modified)
- ~ `mumu_controller.py` (modified)
- ~ `recovery_runner.py` (modified)
- ~ `tests/test_hupsms_client.py` (modified)
- ~ `tests/test_performance_corn.py` (modified)
- ~ `ui/main_window.py` (modified)
- ~ `ui_driver.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.18.0] — 2026-12-24 17:21:57
- **Release**: `v1.18.0 — Eradicate-resend-otp-completely-enforce-strictly-passive (2026-12-24)`
- **Level / Type**: `MINOR` / `feat` (from `v1.17.2`)
- **Summary**: Eradicate RESEND_OTP completely (enforce strictly passive WAIT_OTP + single_shot OTP submit guard) and upgrade smart_click() 3-tier resilient click engine (<=3-level parent walk, dynamic bounds ADB tap, 80ms short swipe, post-click verification, IME auto-hide, red-box debug_clicks artifacts); live-verified 3/3 rounds minimized on vbap1 and 52/52 unit tests pass
- **Diff Stat**: `11 files changed, 820 insertions(+), 131 deletions(-)`
- **Key Files**:
- + `tests/test_smart_click.py` (added)
- ~ `cli.py` (modified)
- ~ `config.py` (modified)
- ~ `config/selectors.json` (modified)
- ~ `core/ui_actions.py` (modified)
- ~ `hupsms_client.py` (modified)
- ~ `macro_runner.py` (modified)
- ~ `mumu_controller.py` (modified)
- ~ `tests/test_hupsms_client.py` (modified)
- ~ `ui/main_window.py` (modified)
- ~ `ui_driver.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.17.2] — 2026-12-24 16:53:25
- **Release**: `v1.17.2 — Fix-phase-4-create-post-failing-to (2026-12-24)`
- **Level / Type**: `PATCH` / `fix` (from `v1.17.1`)
- **Summary**: Fix Phase 4 create_post failing to publish (verify pasted text landed in EditText, tap lower safe zone below y<=144 overlay, retry with neutral-header focus blur + native Accessibility click, strictly verify composer closes or upload completes before returning, never false-succeed into Step 5 Back/Cancel; 48/48 tests pass)
- **Diff Stat**: `1 file changed, 283 insertions(+), 71 deletions(-)`
- **Key Files**:
- + `tests/test_post_publish.py` (added)
- ~ `vbap_smart_macro.py` (modified)

## [v1.17.1] — 2026-12-24 16:42:03
- **Release**: `v1.17.1 — Remove-10-attempt-out-of-stock-limit (2026-12-24)`
- **Level / Type**: `PATCH` / `fix` (from `v1.17.0`)
- **Summary**: Remove 10-attempt out-of-stock limit (default no_number_max_retries=0 polls indefinitely until stock returns or manual stop, with overflow guard, bounded attempt history, and live GUI wait status; 43/43 tests pass)
- **Diff Stat**: `5 files changed, 72 insertions(+), 10 deletions(-)`
- **Key Files**:
- ~ `cli.py` (modified)
- ~ `config.py` (modified)
- ~ `hupsms_client.py` (modified)
- ~ `macro_runner.py` (modified)
- ~ `tests/test_hupsms_client.py` (modified)

## [v1.17.0] — 2026-12-24 16:34:32
- **Release**: `v1.17.0 — Redesign-desktop-gui-to-high-dpi-pyqt6 (2026-12-24)`
- **Level / Type**: `MINOR` / `feat` (from `v1.16.2`)
- **Summary**: Redesign desktop GUI to High-DPI PyQt6 VBAP Studio (UI/UX Pro Max Dark/Light themes, vector SVG icons, semantic status pills, live filtered log console) and eliminate extra terminal tab with pythonw zero-terminal launchers (41/41 tests pass)
- **Diff Stat**: `4 files changed, 94 insertions(+), 913 deletions(-)`
- **Key Files**:
- + `VBAP_Studio.pyw` (added)
- + `VBAP_Studio.vbs` (added)
- + `assets/` (added)
- + `design-system/` (added)
- + `tests/test_gui_studio.py` (added)
- + `ui/` (added)
- ~ `.gitignore` (modified)
- ~ `README.md` (modified)
- ~ `gui.py` (modified)
- ~ `run_tool.bat` (modified)

## [v1.16.2] — 2026-12-24 13:36:57
- **Release**: `v1.16.2 — Fix-intermittent-android-anr-app-not-responding (2026-12-24)`
- **Level / Type**: `PATCH` / `fix` (from `v1.16.1`)
- **Summary**: Fix intermittent Android ANR (App not responding): add Tier 0 ANR Guard (aerr_wait then force-stop+relaunch), dump_hierarchy throttle, non-blocking u2 configurator, auto-disable animations, PSS memory health check, host low-RAM warning (37/37 tests pass)
- **Diff Stat**: `7 files changed, 484 insertions(+), 7 deletions(-)`
- **Key Files**:
- ~ `config/recovery.json` (modified)
- ~ `config/selectors.json` (modified)
- ~ `macro_runner.py` (modified)
- ~ `mumu_controller.py` (modified)
- ~ `recovery_runner.py` (modified)
- ~ `tests/test_recovery_runner.py` (modified)
- ~ `ui_driver.py` (modified)

## [v1.16.1] — 2026-12-24 13:12:26
- **Release**: `v1.16.1 — Optimize-post-otp-smart-waits-config-performance (2026-12-24)`
- **Level / Type**: `PATCH` / `perf` (from `v1.16.0`)
- **Summary**: Optimize post-OTP smart waits (config/performance.json), remove all 57 literal sleeps, skip redundant Profile detour, add exact 20/20 corn bundle + counter-verified deficit top-up + anti-oversend guard + per-step timings (35/35 unit tests pass)
- **Diff Stat**: `2 files changed, 415 insertions(+), 251 deletions(-)`
- **Key Files**:
- + `config/performance.json` (added)
- + `tests/test_performance_corn.py` (added)
- ~ `macro_runner.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.16.0] — 2026-12-24 13:05:16
- **Release**: `v1.16.0 — Add-2-layer-fault-tolerant-architecture-ui (2026-12-24)`
- **Level / Type**: `MINOR` / `feat` (from `v1.15.0`)
- **Summary**: Add 2-layer fault-tolerant architecture: ui_driver.py (detect_current_screen, Tier-4 per-device/step artifacts), recovery_runner.py + config/recovery.json (CheckpointStore + 4-tier Recovery + Idempotency guards), remove all remaining pixel thresholds and dead helpers, default bring_to_front=False, 29 unit tests pass and live-verified minimized on vbap1
- **Diff Stat**: `4 files changed, 197 insertions(+), 99 deletions(-)`
- **Key Files**:
- + `config/recovery.json` (added)
- + `recovery_runner.py` (added)
- + `tests/test_recovery_runner.py` (added)
- + `ui_driver.py` (added)
- ~ `config/selectors.json` (modified)
- ~ `gui.py` (modified)
- ~ `mumu_controller.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.15.0] — 2026-12-24 12:56:19
- **Release**: `v1.15.0 — Upgrade-out-of-stock-handling-kho-het (2026-12-24)`
- **Level / Type**: `MINOR` / `feat` (from `v1.14.1`)
- **Summary**: Upgrade out-of-stock handling ('Kho het so' detection + anti-spam WAITING_STOCK cooldown + fallback serviceId cycling) and 3-min OTP timeout recovery (free mid-wait 'Gui lai ma' resend at 65s + auto Back to RegisterScreen before renting next phone + cooldown), 22 unit tests pass
- **Diff Stat**: `7 files changed, 494 insertions(+), 28 deletions(-)`
- **Key Files**:
- ~ `cli.py` (modified)
- ~ `config.py` (modified)
- ~ `gui.py` (modified)
- ~ `hupsms_client.py` (modified)
- ~ `macro_runner.py` (modified)
- ~ `mumu_controller.py` (modified)
- ~ `tests/test_hupsms_client.py` (modified)

## [v1.14.1] — 2026-12-24 12:50:37
- **Release**: `v1.14.1 — Split-chained-adb-shell-input-in-fill (2026-12-24)`
- **Level / Type**: `PATCH` / `fix` (from `v1.14.0`)
- **Summary**: Split chained ADB shell input in fill_register_profile and paste_text into short calls with timeout retry (fixes 15-20s MuMu 12 stalls); live-verified minimized on vbap1 (form+DOB 2.0s, phone 473ms, OTP keyevents 519ms)
- **Diff Stat**: `1 file changed, 47 insertions(+), 24 deletions(-)`
- **Key Files**:
- ~ `mumu_controller.py` (modified)

## [v1.14.0] — 2026-12-24 12:46:29
- **Release**: `v1.14.0 — Live-verify-all-11-vbap-screens-on (2026-12-24)`
- **Level / Type**: `MINOR` / `feat` (from `v1.13.0`)
- **Summary**: Live-verify all 11 VBAP screens on vbap1, switch to 100% XML selectors (zero screencap loops!), fix post.publish enabled=true and sticky Profile '...' icon, update target_user to giahoaino1, add wait_screen_ready/safe_input_text, 18 unit tests pass
- **Diff Stat**: `5 files changed, 256 insertions(+), 335 deletions(-)`
- **Key Files**:
- ~ `config.py` (modified)
- ~ `config/selectors.json` (modified)
- ~ `core/ui_actions.py` (modified)
- ~ `tests/test_ui_actions.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.13.0] — 2026-12-24 12:32:48
- **Release**: `v1.13.0 — Upgrade-window-independent-ui-action-layer-core (2026-12-24)`
- **Level / Type**: `MINOR` / `feat` (from `v1.12.0`)
- **Summary**: Upgrade window-independent UI Action Layer (core/ui_actions.py + config/selectors.json), dynamic wm size ratios, fix 10s u2 click waitForIdle stall (210-630ms via direct ADB touch), throttle screencap fallback, error XML/PNG logs, 17 unit tests pass
- **Diff Stat**: `5 files changed, 412 insertions(+), 287 deletions(-)`
- **Key Files**:
- + `config/` (added)
- + `core/` (added)
- + `tests/test_ui_actions.py` (added)
- ~ `gui.py` (modified)
- ~ `macro_runner.py` (modified)
- ~ `mmor_player.py` (modified)
- ~ `mumu_controller.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.12.0] — 2026-12-24 12:24:19
- **Release**: `v1.12.0 — Rebuild-fault-tolerant-hupsms-otp-client-state (2026-12-24)`
- **Level / Type**: `MINOR` / `feat` (from `v1.11.2`)
- **Summary**: Rebuild fault-tolerant HupSMS OTP client (State Machine, timeout 180s + OTP rescue, duplicate phone blacklist, fallback serviceId, RATE_LIMIT/5xx backoff, JSONL reconciliation log, 11 unit tests)
- **Diff Stat**: `7 files changed, 1453 insertions(+), 112 deletions(-)`
- **Key Files**:
- + `tests/` (added)
- ~ `.gitignore` (modified)
- ~ `cli.py` (modified)
- ~ `config.py` (modified)
- ~ `gui.py` (modified)
- ~ `hupsms_client.py` (modified)
- ~ `macro_runner.py` (modified)
- ~ `mumu_controller.py` (modified)

## [v1.11.2] — 2026-12-23 23:40:37
- **Release**: `v1.11.2 — Sua-6-loi-thuc-te-tu-buoc (2026-12-23)`
- **Level / Type**: `PATCH` / `fix` (from `v1.11.1`)
- **Summary**: Sua 6 loi thuc te tu buoc doi AVT tro di (da test song het tren vbap1): CameraScreen cho bind & retry nut tai len, picker doi list API & bo hide_keyboard lam dong modal, phan biet header modal vs placeholder EditText, cuon thong minh 2 chieu EditProfile, tranh bam nham banner '1 anh' trong composer + retry nut thu vien & doi nut Dang bat, poll + cuon len nut '...' ProfileScreen
- **Diff Stat**: `1 file changed, 227 insertions(+), 119 deletions(-)`
- **Key Files**:
- ~ `vbap_smart_macro.py` (modified)

## [v1.11.1] — 2026-12-23 23:29:49
- **Release**: `v1.11.1 — Sua-dut-diem-loi-chon-ngay-sinh (2026-12-23)`
- **Level / Type**: `PATCH` / `fix` (from `v1.11.0`)
- **Summary**: Sua dut diem loi chon ngay sinh RegisterScreen khi chay song song: bam dung icon lich ben phai register-dob tu XML ViewGroup, poll 'Xong' 0.15s (bo double-tap dong modal), ho tro modal da mo san va do dong vung vuot cot nam
- **Diff Stat**: `1 file changed, 120 insertions(+), 57 deletions(-)`
- **Key Files**:
- ~ `mumu_controller.py` (modified)

## [v1.11.0] — 2026-12-23 23:26:13
- **Release**: `v1.11.0 — Tich-hop-engine-uiautomator2-thuong-tru-json (2026-12-23)`
- **Level / Type**: `MINOR` / `feat` (from `v1.10.0`)
- **Summary**: Tich hop engine uiautomator2 thuong tru (JSON-RPC song song) cho dump_ui_xml/tap/swipe/long_click/focus: nhanh hon 10x-75x (47-188ms thay vi 3.5s), giam tai CPU/RAM, het loi Killed va stagger 0.5s
- **Diff Stat**: `3 files changed, 226 insertions(+), 78 deletions(-)`
- **Key Files**:
- ~ `macro_runner.py` (modified)
- ~ `mumu_controller.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.10.0] — 2026-12-23 23:19:48
- **Release**: `v1.10.0 — Sua-tan-goc-loi-khong-thao-tac (2026-12-23)`
- **Level / Type**: `MINOR` / `feat` (from `v1.9.3`)
- **Summary**: Sua tan goc loi khong thao tac duoc da may: dump_ui_xml atomic PID-scoped + --compressed + don zombie uiautomator, chuyen 6 pha Smart Macro sang chon dung nut XML (bo toa do mu/silent fallback), xac minh DOB <2006 va chan mua so ngoai RegisterScreen
- **Diff Stat**: `3 files changed, 693 insertions(+), 263 deletions(-)`
- **Key Files**:
- ~ `macro_runner.py` (modified)
- ~ `mumu_controller.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.9.3] — 2026-12-23 23:00:12
- **Release**: `v1.9.3 — Tang-do-on-dinh-chay-nhieu-may (2026-12-23)`
- **Level / Type**: `PATCH` / `fix` (from `v1.9.2`)
- **Summary**: Tang do on dinh chay nhieu may ao MuMu: ADB auto-reconnect + khoa theo serial, khoa RPC MuMuManager, khoa/bo tranh clip.exe, stagger khoi dong 1.8s, tu khoi phuc loi VM tam trong vong lap va reset co is_error
- **Diff Stat**: `3 files changed, 147 insertions(+), 41 deletions(-)`
- **Key Files**:
- ~ `macro_runner.py` (modified)
- ~ `mumu_controller.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.9.2] — 2026-12-23 22:48:17
- **Release**: `v1.9.2 — Fix-loi-app-chua-kip-cong-du (2026-12-23)`
- **Level / Type**: `PATCH` / `fix` (from `v1.9.1`)
- **Summary**: Fix loi app chua kip cong du 20 bap: tu keo refresh ProfileScreen cho du bap, thu lai va tu ha muc bap (10/5) hoac bo qua an toan sang Dang xuat
- **Diff Stat**: `1 file changed, 208 insertions(+), 31 deletions(-)`
- **Key Files**:
- ~ `vbap_smart_macro.py` (modified)

## [v1.9.1] — 2026-12-23 22:36:08
- **Release**: `v1.9.1 — Sua-loi-chua-bam-bo-qua-sau (2026-12-23)`
- **Level / Type**: `PATCH` / `fix` (from `v1.9.0`)
- **Summary**: Sua loi chua bam Bo qua sau buoc dat ten: check nen trang 2 ben (320/580,1352), cho 6.5s va guard lai truoc khi bam tab Ho so
- **Diff Stat**: `1 file changed, 25 insertions(+), 10 deletions(-)`
- **Key Files**:
- ~ `vbap_smart_macro.py` (modified)

## [v1.9.0] — 2026-12-23 22:30:53
- **Release**: `v1.9.0 — Them-tinh-nang-tao-vong-lap-n (2026-12-23)`
- **Level / Type**: `MINOR` / `feat` (from `v1.8.2`)
- **Summary**: Them tinh nang tao vong lap (N vong / Lap vo han ∞ / Nghi giua vong) giu nguyen tang toc an toan
- **Diff Stat**: `4 files changed, 111 insertions(+), 11 deletions(-)`
- **Key Files**:
- ~ `README.md` (modified)
- ~ `cli.py` (modified)
- ~ `gui.py` (modified)
- ~ `macro_runner.py` (modified)

## [v1.8.2] — 2026-12-23 22:28:50
- **Release**: `v1.8.2 — Tang-toc-an-toan-smart-macro-polling (2026-12-23)`
- **Level / Type**: `PATCH` / `perf` (from `v1.8.1`)
- **Summary**: Tang toc an toan Smart Macro & polling (~25-35%) va bo hoan toan che do tao vong lap
- **Diff Stat**: `5 files changed, 54 insertions(+), 85 deletions(-)`
- **Key Files**:
- ~ `README.md` (modified)
- ~ `cli.py` (modified)
- ~ `gui.py` (modified)
- ~ `macro_runner.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.8.1] — 2026-12-23 22:21:19
- **Release**: `v1.8.1 — Thiet-ke-lai-giao-dien-gui-2 (2026-12-23)`
- **Level / Type**: `PATCH` / `fix` (from `v1.8.0`)
- **Summary**: Thiet ke lai giao dien GUI 2 cot + Tab gon gang (1140x650) vua khit man hinh 1280x720, het bi che nut
- **Diff Stat**: `1 file changed, 251 insertions(+), 253 deletions(-)`
- **Key Files**:
- ~ `gui.py` (modified)

## [v1.8.0] — 2026-12-23 22:16:15
- **Release**: `v1.8.0 — Nang-cap-smart-macro-6-pha-day (2026-12-23)`
- **Level / Type**: `MINOR` / `feat` (from `v1.7.0`)
- **Summary**: Nang cap Smart Macro 6 pha day du: Dat ten -> Bo qua menu ho so -> AVT -> DN/Ha Noi/Luu -> Dang bai anh #5 -> Tu dong bam nut xam (450,1515) bo qua 2 bang nhiem vu -> Tha 20 bap giahoai -> Dang xuat/Vao lang/Tao TK
- **Diff Stat**: `4 files changed, 242 insertions(+), 23 deletions(-)`
- **Key Files**:
- ~ `README.md` (modified)
- ~ `cli.py` (modified)
- ~ `gui.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.7.0] — 2026-12-23 21:58:30
- **Release**: `v1.7.0 — Tong-hop-tron-goi-master-macro-vbap (2026-12-23)`
- **Level / Type**: `MINOR` / `feat` (from `v1.6.0`)
- **Summary**: Tong hop tron goi Master Macro VBAP khep kin 7 buoc + vong lap: Dien form, Mua so, OTP tuc thi, AVT, DN/Ha Noi, Dang bai tho anh #5, Tha 20 bap giahoai, Dang xuat -> Vao lang -> Tao tai khoan
- **Diff Stat**: `5 files changed, 456 insertions(+), 204 deletions(-)`
- **Key Files**:
- ~ `README.md` (modified)
- ~ `cli.py` (modified)
- ~ `gui.py` (modified)
- ~ `macro_runner.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.6.0] — 2026-12-23 21:55:02
- **Release**: `v1.6.0 — Them-buoc-tim-user-giahoai-trong-env (2026-12-23)`
- **Level / Type**: `MINOR` / `feat` (from `v1.5.0`)
- **Summary**: Them buoc tim user (giahoai trong .env/GUI), cuon bai moi nhat, nhan giu bap va tha 20 bap vao Smart Macro VBAP
- **Diff Stat**: `5 files changed, 249 insertions(+), 1 deletion(-)`
- **Key Files**:
- ~ `.env.example` (modified)
- ~ `cli.py` (modified)
- ~ `config.py` (modified)
- ~ `gui.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.5.0] — 2026-12-23 21:51:18
- **Release**: `v1.5.0 — Them-buoc-dang-bai-tho-kem-anh (2026-12-23)`
- **Level / Type**: `MINOR` / `feat` (from `v1.4.0`)
- **Summary**: Them buoc dang bai tho kem anh so 5 vao Smart Macro VBAP (default_post.txt + UI editor) va fix clipped header label
- **Diff Stat**: `3 files changed, 209 insertions(+), 18 deletions(-)`
- **Key Files**:
- + `default_post.txt` (added)
- ~ `cli.py` (modified)
- ~ `gui.py` (modified)
- ~ `vbap_smart_macro.py` (modified)

## [v1.4.0] — 2026-12-23 21:46:16
- **Release**: `v1.4.0 — Them-smart-macro-vbap-vbap-smart-macro (2026-12-23)`
- **Level / Type**: `MINOR` / `feat` (from `v1.3.1`)
- **Summary**: Them Smart Macro VBAP (vbap_smart_macro.py): tu doi AVT, chon Doanh Nghiep Khac, chon Ha Noi va Luu ho so
- **Diff Stat**: `4 files changed, 183 insertions(+), 22 deletions(-)`
- **Key Files**:
- + `vbap_smart_macro.py` (added)
- ~ `cli.py` (modified)
- ~ `config.py` (modified)
- ~ `gui.py` (modified)
- ~ `macro_runner.py` (modified)

## [v1.3.1] — 2026-12-23 21:16:33
- **Release**: `v1.3.1 — Dan-otp-tuc-thi-0-4s-bang (2026-12-23)`
- **Level / Type**: `PATCH` / `perf` (from `v1.3.0`)
- **Summary**: Dan OTP tuc thi (~0.4s) bang cach bo qua uiautomator dump bi treo 10-15s va giam poll OTP con 1.5s
- **Diff Stat**: `2 files changed, 17 insertions(+), 34 deletions(-)`
- **Key Files**:
- ~ `macro_runner.py` (modified)
- ~ `mumu_controller.py` (modified)

## [v1.3.0] — 2026-12-23 21:05:01
- **Release**: `v1.3.0 — Tu-dong-xac-minh-qua-man-hinh (2026-12-23)`
- **Level / Type**: `MINOR` / `feat` (from `v1.2.6`)
- **Summary**: Tu dong xac minh qua man hinh OTP va chay macro MuMu Operation Recorder (VBAP(1).mmor) song song tung may ao
- **Diff Stat**: `5 files changed, 264 insertions(+)`
- **Key Files**:
- + `mmor_player.py` (added)
- ~ `cli.py` (modified)
- ~ `config.py` (modified)
- ~ `gui.py` (modified)
- ~ `macro_runner.py` (modified)
- ~ `mumu_controller.py` (modified)

## [v1.2.6] — 2026-12-23 20:57:40
- **Release**: `v1.2.6 — Chon-nam-sinh-2006-chac-chan-2 (2026-12-23)`
- **Level / Type**: `PATCH` / `fix` (from `v1.2.5`)
- **Summary**: Chon nam sinh <2006 chac chan (2 nhip keo muot 320ms + bat chinh xac nut Xong + xac minh lai)
- **Diff Stat**: `1 file changed, 44 insertions(+), 27 deletions(-)`
- **Key Files**:
- ~ `mumu_controller.py` (modified)

## [v1.2.5] — 2026-12-23 20:55:13
- **Release**: `v1.2.5 — Sua-loi-doc-nham-xml-cu-khi (2026-12-23)`
- **Level / Type**: `PATCH` / `fix` (from `v1.2.4`)
- **Summary**: Sua loi doc nham XML cu khi UI dang dem nguoc va chuyen nhap OTP sang hardware keyevent (7..16)
- **Diff Stat**: `2 files changed, 26 insertions(+), 4 deletions(-)`
- **Key Files**:
- ~ `hupsms_client.py` (modified)
- ~ `mumu_controller.py` (modified)

## [v1.2.4] — 2026-12-23 20:51:34
- **Release**: `v1.2.4 — Bat-chinh-xac-viewgroup-otp-input-container (2026-12-23)`
- **Level / Type**: `PATCH` / `fix` (from `v1.2.3`)
- **Summary**: Bat chinh xac ViewGroup otp-input-container (450, 399) va fallback khi UI dem nguoc khong dump duoc
- **Diff Stat**: `1 file changed, 21 insertions(+), 3 deletions(-)`
- **Key Files**:
- ~ `mumu_controller.py` (modified)

## [v1.2.3] — 2026-12-23 20:43:18
- **Release**: `v1.2.3 — Sua-tu-dan-otp-cho-ca-man (2026-12-23)`
- **Level / Type**: `PATCH` / `fix` (from `v1.2.2`)
- **Summary**: Sua tu dan OTP cho ca man hinh 6 o va 1 o trong va xac minh lai ngay sinh <2006 sau khi bam Xong
- **Diff Stat**: `1 file changed, 88 insertions(+), 17 deletions(-)`
- **Key Files**:
- ~ `mumu_controller.py` (modified)

## [v1.2.2] — 2026-12-23 20:38:34
- **Release**: `v1.2.2 — Sua-loi-khong-dien-ho-ten-do (2026-12-23)`
- **Level / Type**: `PATCH` / `fix` (from `v1.2.1`)
- **Summary**: Sua loi khong dien Ho ten do modal dong cham va chuan hoa toa do vuot nam sinh <2006 cho ca vbap1/vbap2
- **Diff Stat**: `1 file changed, 34 insertions(+), 18 deletions(-)`
- **Key Files**:
- ~ `mumu_controller.py` (modified)

## [v1.2.1] — 2026-12-23 20:32:02
- **Release**: `v1.2.1 — Tang-toc-do-dien-form-gap-8 (2026-12-23)`
- **Level / Type**: `PATCH` / `perf` (from `v1.2.0`)
- **Summary**: Tang toc do dien form gap 8-15x: gop lenh ADB batch va vuot nhanh nam sinh duoi 2006
- **Diff Stat**: `2 files changed, 82 insertions(+), 29 deletions(-)`
- **Key Files**:
- ~ `gui.py` (modified)
- ~ `mumu_controller.py` (modified)

## [v1.2.0] — 2026-12-23 20:29:18
- **Release**: `v1.2.0 — Them-tu-dien-tron-bo-form-dang (2026-12-23)`
- **Level / Type**: `MINOR` / `feat` (from `v1.1.0`)
- **Summary**: Them tu dien tron bo form Dang ky VBAP (Ho ten, Ngay sinh wheel picker, Mat khau) truoc khi mua so
- **Diff Stat**: `6 files changed, 310 insertions(+)`
- **Key Files**:
- ~ `.env.example` (modified)
- ~ `cli.py` (modified)
- ~ `config.py` (modified)
- ~ `gui.py` (modified)
- ~ `macro_runner.py` (modified)
- ~ `mumu_controller.py` (modified)

## [v1.1.0] — 2026-12-23 20:22:27
- **Release**: `v1.1.0 — Nang-cap-multi-mumu-macro-song-song (2026-12-23)`
- **Level / Type**: `MINOR` / `feat` (from `v1.0.0`)
- **Summary**: Nang cap Multi-MuMu Macro song song moi may 1 so rieng va tu bam Dang ky + dan OTP
- **Diff Stat**: `3 files changed, 370 insertions(+), 285 deletions(-)`
- **Key Files**:
- + `macro_runner.py` (added)
- ~ `cli.py` (modified)
- ~ `gui.py` (modified)
- ~ `mumu_controller.py` (modified)

## [v1.0.0] — 2026-12-23 20:16:32
- **Release**: `v1.0.0 — Initial Release`
- **Level / Type**: `INITIAL` / `feat` (Initial Baseline)
- **Summary**: Tao tool ket noi HupSMS API mua so OTP va dan vao may ao MuMuPlayer 12
- **Diff Stat**: `10 initial project files`
- **Key Files**:
- + `.env` (added)
- + `.env.example` (added)
- + `.gitignore` (added)
- + `README.md` (added)
- + `cli.py` (added)
- + `config.py` (added)
- + `gui.py` (added)
- + `hupsms_client.py` (added)
- + `mumu_controller.py` (added)
- + `run_tool.bat` (added)
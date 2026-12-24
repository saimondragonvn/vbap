# VBAP Multi-MuMu Master Macro (`v2.0.0`)

Tool tự động hóa **trọn vòng khép kín** chạy song song nhiều máy ảo **MuMuPlayer 12** (`vbap1`, `vbap2`, ...), kết nối **HupSMS API v1** (mỗi máy nhận 1 số riêng biệt).

## Quy trình khép kín 1 Macro (7 bước + Tạo vòng lặp N lần hoặc ∞)

0. **Điền form Đăng ký** (`RegisterScreen`): Họ tên, Mật khẩu, Xác nhận MK (gộp 1 lệnh ADB batch) + Ngày sinh `< 2006` (2 nhịp kéo mượt `320ms` + tự dò nút `Xong` + xác minh).
1. **Mua số HupSMS riêng** (`_rent_lock`): Khóa tuần tự tránh trùng/rate-limit khi chạy nhiều máy ảo song song.
2. **Dán SĐT** (`register-phone`).
3. **Ẩn bàn phím & bấm `Đăng ký`** (`y >= 700`).
4. **Chờ OTP** (poll mỗi `1.5s`).
5. **Dán OTP tức thì (~0.4s)**: Bỏ qua `uiautomator dump` bị treo trên màn đếm ngược, bấm thẳng `otp-input-container (450, 399)` + `input keyevent 7..16`.
6. **Xác minh rời màn hình OTP**.
7. **Smart Macro VBAP 6 pha (`vbap_smart_macro.py`)**:
   - **7.1 Đặt tên & bỏ qua menu hồ sơ**: `UpdateDisplayNameScreen` → nhập tên → `Tiếp tục` → phát hiện overlay `Hoàn thiện hồ sơ` bằng raw RGBA `screencap` (0.15s) → bấm **`Bỏ qua` `(450, 1352)`**.
   - **7.2 Đổi ảnh đại diện**: `ProfileScreen` → `Đổi ảnh đại diện` → `Mở thư viện` → chọn ảnh (random/cố định) → `Thêm` → upload `↑`.
   - **7.3 Cập nhật hồ sơ**: `...` → `Thông tin cá nhân` → `Doanh Nghiệp Khác` + `Hà Nội` → `Lưu` → tự bấm nút xám **`(450, 1515)`** đóng bảng `Chúc mừng! Hoàn thành nhiệm vụ` #1.
   - **7.4 Đăng bài viết**: `NewsfeedScreen` → cuộn lên đầu → xác minh mở `Bài viết mới` → đính **ảnh số 5** trước → gõ bài thơ tiếng Việt UTF-8 từ `default_post.txt` → chờ `1.5s` → bấm `Đăng` → tự bấm nút xám **`(450, 1515)`** đóng bảng `Chúc mừng! Hoàn thành nhiệm vụ` #2.
   - **7.5 Tìm user & thả bắp**: `SearchScreen` → gõ `VBAP_TARGET_USER` (`giahoai`) → bài mới nhất → nhấn giữ `Tặng bắp` `900ms` → bấm `Tặng 20 bắp`.
   - **7.6 Đăng xuất → Vào làng → Tạo tài khoản**: `ProfileSettingScreen` → `Đăng xuất` → xác nhận `Đăng xuất` → `Vào làng` → `Đăng ký` → quay về đúng `RegisterScreen` cho vòng tiếp theo!

## Cấu hình `.env`

Sao chép `.env.example` thành `.env`:

```env
HUPSMS_API_KEY=your_hupsms_api_key_here
HUPSMS_BASE_URL=https://hupsms.com
MUMU_ADB_PATH=D:\Program Files\Netease\MuMuPlayer\nx_device\12.0\shell\adb.exe
MUMU_MANAGER_PATH=D:\Program Files\Netease\MuMuPlayer\nx_main\MuMuManager.exe
MUMU_DEFAULT_INSTANCE=vbap1
VBAP_DEFAULT_FULLNAME=ngochuong
VBAP_DEFAULT_DOB=13/02/2000
VBAP_DEFAULT_PASSWORD=your_password_here
VBAP_DEFAULT_COMPANY=Doanh Nghiệp Khác
VBAP_DEFAULT_LOCATION=Hà Nội
VBAP_TARGET_USER=giahoai
VBAP_CORN_AMOUNT=20
MUMU_DEFAULT_MMOR=VBAP(1).mmor
```

## Chạy nhanh

### 1. Giao diện Desktop (VBAP Studio — PyQt6 High-DPI, không hiện cửa sổ Terminal)
- **Khuyên dùng (0 cửa sổ Terminal):** Nhấn đúp `VBAP Studio.lnk` hoặc `VBAP_Studio.vbs` hoặc `VBAP_Studio.pyw`.
- **Hoặc dùng `run_tool.bat`:** Tự động gọi `pythonw.exe` chạy ngầm và tự đóng tab terminal ngay lập tức.
- **Từ dòng lệnh (nếu muốn xem stdout):**
```powershell
pythonw gui.py
```

### 2. Dòng lệnh (CLI)
```powershell
# Chạy trọn gói song song tất cả máy ảo đang mở (1 lượt/máy)
python cli.py --macro-all --service-id 180205

# Chạy lặp 5 vòng liên tiếp mỗi máy (nghỉ 1.0s giữa mỗi vòng)
python cli.py --macro-all --service-id 180205 --loops 5 --loop-delay 1.0

# Chạy lặp vô hạn (tự dừng khi hết số dư HupSMS hoặc bấm Ctrl+C)
python cli.py --macro-all --service-id 180205 --infinite

# Chỉ test từng phần (0đ)
python cli.py --fill-only --mumu vbap1
python cli.py --smart-macro-only --mumu vbap1
python cli.py --corn-only --mumu vbap1 --target-user giahoai --corn-amount 20
python cli.py --logout-only --mumu vbap1
```

# VBAP HupSMS → MuMuPlayer 12 Tool

Tool tự động kết nối API từ **HupSMS** (`https://hupsms.com/api/v1`), mua số điện thoại OTP, tự động chuyển cửa sổ sang máy ảo **MuMuPlayer 12** đang mở, dán số qua ADB và tự động chờ lấy mã OTP.

## Cấu trúc dự án

- `config.py` — Nạp cấu hình và API key từ `.env` (không hardcode key trong source).
- `hupsms_client.py` — Client gọi HupSMS API v1 (`balance`, `services`, `rent`, `check/:id`, `cancel/:id`, `rerent`).
- `mumu_controller.py` — Tự động quét máy ảo MuMu đang chạy qua `MuMuManager.exe`, focus cửa sổ, kết nối ADB, tìm ô nhập SĐT/OTP bằng UIAutomator hoặc dán trực tiếp.
- `gui.py` — Giao diện Desktop Tkinter (chỉ dùng thư viện chuẩn Python, không cần cài thêm package).
- `cli.py` — Dòng lệnh điều khiển nhanh / tích hợp automation.
- `run_tool.bat` — File chạy nhanh giao diện GUI trên Windows.

## Cấu hình `.env`

Sao chép `.env.example` thành `.env` và điền `HUPSMS_API_KEY`:

```env
HUPSMS_API_KEY=your_hupsms_api_key_here
HUPSMS_BASE_URL=https://hupsms.com
MUMU_ADB_PATH=D:\Program Files\Netease\MuMuPlayer\nx_device\12.0\shell\adb.exe
MUMU_MANAGER_PATH=D:\Program Files\Netease\MuMuPlayer\nx_main\MuMuManager.exe
MUMU_DEFAULT_INSTANCE=vbap1
```

## Cách chạy

### 1. Giao diện Desktop (Khuyên dùng)
Nhấn đúp `run_tool.bat` hoặc chạy:
```powershell
python gui.py
```

### 2. Dòng lệnh (CLI)
```powershell
# Kiểm tra máy ảo MuMu đang mở
python cli.py --list-mumu

# Kiểm tra số dư và tìm ID dịch vụ VBAP
python cli.py --balance --services VBAP

# Mua số, dán sang máy ảo vbap1 và tự chờ lấy OTP
python cli.py --buy --service-id <ID> --mumu vbap1 --wait-otp --auto-paste-otp
```

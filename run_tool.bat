@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "PYTHONW="
for /f "usebackq delims=" %%I in (`where pythonw.exe 2^>nul`) do (
    echo %%I | findstr /i "WindowsApps" >nul
    if errorlevel 1 (
        if not defined PYTHONW set "PYTHONW=%%I"
    )
)

if not defined PYTHONW (
    for /f "usebackq delims=" %%I in (`where pyw.exe 2^>nul`) do (
        if not defined PYTHONW set "PYTHONW=%%I"
    )
)

if defined PYTHONW (
    start "" "%PYTHONW%" "%~dp0gui.py"
    exit /b 0
)

echo [VBAP Studio] Khong tim thay pythonw.exe — chay fallback bang python.exe...
start "" python "%~dp0gui.py"
exit /b 0

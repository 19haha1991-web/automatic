@echo off
cd /d "%~dp0"
chcp 65001 >nul

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" gui.py
) else if exist "D:\Automactic\.venv\Scripts\python.exe" (
    "D:\Automactic\.venv\Scripts\python.exe" gui.py
) else (
    python gui.py
)
if errorlevel 1 (
    echo.
    echo Chuong trinh ket thuc voi loi.
    pause
)

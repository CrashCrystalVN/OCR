@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m booksort.hardware.phone_cam_server
pause

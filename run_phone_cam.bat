@echo off
chcp 65001 >nul
cd /d "%~dp0"
python phone_cam_server.py
pause

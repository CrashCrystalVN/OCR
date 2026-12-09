@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ================================================================
echo   Dang khoi dong BookSort AI (Desktop + Web Database :8080)...
echo ================================================================
python booksort_launcher.py
pause

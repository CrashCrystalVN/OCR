@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ================================================================
echo   Dang khoi dong BookSort AI Desktop (them BOOKSORT_AUTO_START_WEB=1 neu muon tu bat Web :8080)...
echo ================================================================
python booksort_launcher.py
pause

@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo   BOOKSORT AI - KHOI PHUC VE BAN GOC (UNDO 1-CLICK)
echo ============================================================
python undo_restore.py
echo.
pause

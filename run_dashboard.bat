@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ================================================================
echo   BookSort AI - He Quan Tri Co So Du Lieu Thu Vien (SQLite WAL)
echo   Truy cap tren may nay: http://127.0.0.1:8080
echo ================================================================
rem Mac dinh chi mo noi bo 127.0.0.1; neu can chia se LAN hay dat BOOKSORT_ADMIN_PIN truoc khi doi --host 0.0.0.0
python dashboard_server.py --host 127.0.0.1 --port 8080
pause

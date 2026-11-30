@echo off
chcp 65001 >nul
title GO2 Console - Dog WiFi 15729
cd /d "C:\Users\99131\WorkBuddy\2026-11-18-10-26-34"

echo.
echo [1/3] Stopping old console processes...
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Users\99131\WorkBuddy\2026-11-18-10-26-34\stop_console.ps1"
timeout /t 2 /nobreak >nul

echo [2/3] Starting console with Dog WiFi addresses...
echo       dog = 192.168.12.1   arm(RPi) = 192.168.12.101
start "GO2 Console" /D "C:\Users\99131\WorkBuddy\2026-11-18-10-26-34" "C:\Users\99131\WorkBuddy\2026-11-18-10-26-34\.venv\Scripts\python.exe" go2_console.py --no-browser

echo [3/3] Started. Wait 3s then open: http://127.0.0.1:8080
echo       If console window shows connect FAIL, confirm PC is on WiFi 15729.
echo.
timeout /t 4

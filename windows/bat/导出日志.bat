@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup\collect-logs.ps1" 
echo.
pause

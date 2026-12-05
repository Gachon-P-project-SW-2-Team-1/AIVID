@echo off
chcp 65001 >nul
cd /d "%~dp0"
py -3 launcher.py
if errorlevel 9009 python launcher.py
echo.
pause

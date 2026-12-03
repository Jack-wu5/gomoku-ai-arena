@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
echo Starting gomoku live server ...
python server.py --open
if errorlevel 9009 (
  echo.
  echo [fallback] python not found, retry with py -3 ...
  py -3 server.py --open
)
pause

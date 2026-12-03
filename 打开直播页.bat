@echo off
title Open Gomoku Live Page
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

echo Reopening the live board...
echo The running match and server stay unchanged.
echo.

if exist "python\python.exe" goto bundled
python open_page.py
if errorlevel 9009 py -3 open_page.py
goto done

:bundled
"python\python.exe" open_page.py

:done
echo.
pause

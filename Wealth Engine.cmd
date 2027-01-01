@echo off
rem Wealth Engine: starts the app (daily backup and report included) and opens it in the browser.
rem Double-click this file, or a desktop shortcut to it. Close this window to stop the app.
cd /d "%~dp0"
title Wealth Engine

rem Already running? Then just open the browser.
powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8000/health -TimeoutSec 2 | Out-Null; exit 0 } catch { exit 1 }"
if %errorlevel%==0 (
  start "" http://127.0.0.1:8000
  exit /b
)

rem Open the browser a few seconds after the app starts.
start "" /min cmd /c "timeout /t 5 /nobreak >nul & start "" http://127.0.0.1:8000"

rem Make sure the demo/test settings from another window don't leak in.
set WEALTH_DB_PATH=
set WEALTH_AUTO_BACKUP=

uv run python -m uvicorn wealth_engine.main:app --reload
if errorlevel 1 pause

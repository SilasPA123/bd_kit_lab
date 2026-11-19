@echo off
rem Plain Console, Windows. Double-click this file.
rem First run: creates ui\.venv and installs fastapi, uvicorn and httpx into it.
rem Later runs: starts the local console and opens the browser.
rem Nothing is installed outside this folder and no admin rights are needed.
setlocal
cd /d "%~dp0"
title Plain Console
echo Plain Console
echo.

set "PY="
py -3 -c "import sys;raise SystemExit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys;raise SystemExit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1 && set "PY=python"
if not defined PY (
  echo No Python 3.9 or newer was found on this computer.
  echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH",
  echo then run this file again.
  goto :fail
)

if not exist "cluster_profile.json" (
  echo This computer has not been set up yet: there is no cluster_profile.json.
  echo Open Claude Code in this folder and say:
  echo     Read CLAUDE_SETUP_PROMPT.md and set up this machine for me.
  echo See START_HERE.md.
  goto :fail
)

if not exist "ui\.venv\.ready" (
  echo First run. Creating ui\.venv and installing fastapi, uvicorn and httpx.
  echo This needs the internet and takes about a minute.
  echo.
  %PY% -m venv "ui\.venv" || goto :fail
  "ui\.venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check --upgrade pip || goto :fail
  "ui\.venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r "ui\requirements.txt" || goto :fail
  rem The marker is written only after the install succeeds, so a half-built venv is rebuilt next time.
  echo ready> "ui\.venv\.ready"
  echo Done.
  echo.
)

echo Starting the console. The browser opens on its own.
echo Keep this window open while you use it. Press Ctrl+C here to stop.
echo.
"ui\.venv\Scripts\python.exe" "ui\server.py" %*
echo.
echo The console has stopped. You can close this window.
pause
exit /b 0

:fail
echo.
pause
exit /b 1

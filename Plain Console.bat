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

rem The environment is built BEFORE the profile is checked: a fresh clone has no profile yet, and
rem the setup itself needs this venv to run the console's tests.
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

rem Labels instead of a parenthesised block: `set /p` inside a block needs delayed expansion,
rem which is one more thing to get wrong in a file nobody will read.
if exist "cluster_profile.json" goto :haveprofile
echo The environment is ready, but this computer is not set up for the cluster yet.
echo The setup asks you a few questions and takes about five minutes. You will need your
echo Duke password and a Duo approval once, to install your ssh key.
echo.
set "ANS=Y"
set /p "ANS=Run the setup now? [Y/n]: "
if /i "%ANS%"=="n" goto :nosetup
echo.
"ui\.venv\Scripts\python.exe" setup.py
echo.
if exist "cluster_profile.json" goto :haveprofile
:nosetup
echo.
echo There is no cluster_profile.json, so the console has nothing to show.
echo Run this file again when you want to set the machine up, or read START_HERE.md.
goto :fail

:haveprofile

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

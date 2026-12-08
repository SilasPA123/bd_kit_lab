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
call :findpy
if defined PY goto :havepy

echo No Python 3.9 or newer was found on this computer.
echo.
where winget >nul 2>&1 || goto :pymanual
echo This computer has winget, Microsoft's own package manager, so it can be installed for you:
echo.
echo     winget install --id Python.Python.3.12 -e
echo.
echo It installs for your user only, needs no administrator rights, and touches nothing else.
echo 3.12 and not the newest version, because every package the console needs has a ready-made
echo build for 3.12.
echo.
set "ANS=Y"
set /p "ANS=Install Python 3.12 now? [Y/n]: "
if /i "%ANS%"=="n" goto :pymanual
echo.
winget install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements
echo.
call :findpy
if defined PY goto :havepy
rem A fresh install is not on THIS window's PATH: a process reads the PATH when it starts and keeps
rem that copy. So look where winget actually put it before telling anyone to reopen anything.
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%~D\python.exe" set PY="%%~D\python.exe"
if defined PY goto :havepy
echo Python was installed, but this window still has the PATH it started with.
echo Close this window and double-click Plain Console.bat again.
goto :fail

:pymanual
echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH",
echo then close this window and run this file again.
goto :fail

:havepy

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
rem --demo needs no cluster and no setup, so it skips the questions below entirely. That is the
rem whole point of it: whoever has just copied this folder and wants a look has no profile yet.
set "DEMO=no"
echo %* | findstr /C:"--demo" >nul && set "DEMO=yes"
if "%DEMO%"=="yes" goto :haveprofile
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
set "RC=%ERRORLEVEL%"
echo.
if exist "cluster_profile.json" goto :haveprofile
echo The setup did not finish (exit code %RC%).
echo.
rem `pause` below reads ONE key from the console buffer, and a key typed earlier while the setup was
rem running is still sitting in it, so pause can return at once and the window closes with the error
rem still on screen. That is why the setup writes setup.log: it does not depend on this window.
echo Everything it printed, and what every command answered, is in
echo     %CD%\setup.log
echo so nothing is lost when this window closes. Send that file to whoever maintains the kit.
:nosetup
echo.
echo There is no cluster_profile.json, so the console has nothing to show.
echo Run this file again when you want to set the machine up, or read START_HERE.md.
echo To look at the console with no cluster at all, run it with --demo.
goto :fail

:haveprofile

if "%DEMO%"=="yes" echo Starting in DEMO MODE: no cluster, fixture data, nothing can be submitted.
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

rem Called, not jumped to: `call` shares this window's variables, so PY set here is PY out there.
:findpy
py -3 -c "import sys;raise SystemExit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys;raise SystemExit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1 && set "PY=python"
exit /b 0

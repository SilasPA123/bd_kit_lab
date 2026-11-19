#!/usr/bin/env bash
# Plain Console, macOS and Linux. On macOS double-click plain-console.command instead.
# First run: creates ui/.venv and installs fastapi, uvicorn and httpx into it.
# Later runs: starts the local console and opens the browser.
# Nothing is installed outside this folder and no admin rights are needed.
set -u
cd "$(dirname "$0")" || exit 1
echo "Plain Console"
echo

fail() { echo; echo "$1"; echo; read -r -p "Press Enter to close. " _; exit 1; }

PY=""
for cand in python3 python; do
  if command -v "$cand" >/dev/null 2>&1 &&
     "$cand" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,9) else 1)' >/dev/null 2>&1; then
    PY="$cand"; break
  fi
done
[ -n "$PY" ] || fail "No Python 3.9 or newer was found. Install it (macOS: https://www.python.org/downloads/ or brew install python; Linux: your package manager) and run this file again."

# The environment is built BEFORE the profile is checked: a fresh clone has no profile yet,
# and the setup itself needs this venv to run the console's tests.
if [ ! -f ui/.venv/.ready ]; then
  echo "First run. Creating ui/.venv and installing fastapi, uvicorn and httpx."
  echo "This needs the internet and takes about a minute."
  echo
  "$PY" -m venv ui/.venv || fail "Could not create ui/.venv. On Debian or Ubuntu you may need: sudo apt install python3-venv"
  ui/.venv/bin/python -m pip install --quiet --disable-pip-version-check --upgrade pip || fail "pip could not be upgraded."
  ui/.venv/bin/python -m pip install --quiet --disable-pip-version-check -r ui/requirements.txt || fail "The install failed. Check the internet connection and try again."
  # The marker is written only after the install succeeds, so a half-built venv is rebuilt next time.
  echo ready > ui/.venv/.ready
  echo "Done."
  echo
fi

if [ ! -f cluster_profile.json ]; then
  echo "The environment is ready, but this computer is not set up for the cluster yet."
  echo "The setup asks you a few questions and takes about five minutes. You will need your"
  echo "Duke password and a Duo approval once, to install your ssh key."
  echo
  printf 'Run the setup now? [Y/n]: '
  read -r ans || ans=""
  case "$ans" in
    [nN]*) ;;
    *) echo; ui/.venv/bin/python setup.py; echo ;;
  esac
fi
[ -f cluster_profile.json ] || fail "There is no cluster_profile.json, so the console has nothing to show.
Run this file again when you want to set the machine up, or read START_HERE.md."

echo "Starting the console. The browser opens on its own."
echo "Keep this window open while you use it. Press Ctrl+C here to stop."
echo
ui/.venv/bin/python ui/server.py "$@"
echo
echo "The console has stopped. You can close this window."

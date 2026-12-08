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
if [ -z "$PY" ]; then
  echo "No Python 3.9 or newer was found on this computer."
  echo
  # Only the manager this machine actually has gets offered, so nobody is told to run brew on Fedora.
  INSTALL=""
  if command -v brew >/dev/null 2>&1; then INSTALL="brew install python@3.12"
  elif command -v apt-get >/dev/null 2>&1; then INSTALL="sudo apt-get update && sudo apt-get install -y python3 python3-venv"
  elif command -v dnf >/dev/null 2>&1; then INSTALL="sudo dnf install -y python3"
  elif command -v pacman >/dev/null 2>&1; then INSTALL="sudo pacman -S --noconfirm python"
  fi
  # macOS has /usr/bin/python3 whether or not there is a Python behind it: it is a stub that asks
  # for the Xcode command line tools and fails until they are installed. So "no Python was found" is
  # bewildering on a Mac, where `which python3` answers. Say which case it is.
  if [ "$(uname -s)" = "Darwin" ] && command -v python3 >/dev/null 2>&1; then
    echo "macOS does have /usr/bin/python3, but it is a placeholder that only works once Apple's"
    echo "command line tools are installed, which is why it did not answer above. Either:"
    echo
    echo "    xcode-select --install          # Apple's own, a few minutes, no admin rights"
    echo
    echo "or install Python from https://www.python.org/downloads/ (the .pkg, 3.12 or newer)."
    echo "Then run this file again."
    echo
  fi
  [ -n "$INSTALL" ] || fail "Install Python 3.9 or newer (https://www.python.org/downloads/, or your package manager) and run this file again."
  echo "This computer can install it with:"
  echo
  echo "    $INSTALL"
  echo
  case "$INSTALL" in
    sudo*) echo "That line starts with sudo, so it will ask for YOUR OWN password, not a Duke one."; echo ;;
  esac
  printf 'Run that now? [Y/n]: '
  read -r ans || ans=""
  case "$ans" in
    [nN]*) fail "Nothing was installed. Run this file again once Python is there." ;;
  esac
  echo
  sh -c "$INSTALL" || fail "That did not finish. Run the line yourself in a terminal and read the error it prints."
  echo
  for cand in python3.12 python3 python; do
    if command -v "$cand" >/dev/null 2>&1 &&
       "$cand" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,9) else 1)' >/dev/null 2>&1; then
      PY="$cand"; break
    fi
  done
  [ -n "$PY" ] || fail "Python was installed, but this shell still has the PATH it started with.
Close this window, open a new one, and run this file again."
fi

# Debian and Ubuntu split the venv machinery into a separate package, and the failure only shows up
# at creation time as "ensurepip is not available", which reads like a bug in this script.
if ! "$PY" -c 'import ensurepip' >/dev/null 2>&1; then
  echo "This Python cannot create virtual environments: the ensurepip module is missing."
  if command -v apt-get >/dev/null 2>&1; then
    echo "On Debian and Ubuntu that is a separate package:"
    echo
    echo "    sudo apt-get install -y python3-venv"
    echo
    printf 'Run that now? [Y/n]: '
    read -r ans || ans=""
    case "$ans" in
      [nN]*) fail "Nothing was installed." ;;
    esac
    sudo apt-get install -y python3-venv || fail "That did not finish. Run it yourself and read the error."
  else
    fail "Install the venv or ensurepip package for your Python and run this file again."
  fi
fi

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

# --demo needs no cluster and no setup, so it skips the questions below entirely. That is the whole
# point of it: the person who has just cloned this and wants a look is the one with no profile yet.
DEMO=no
for arg in "$@"; do
  [ "$arg" = "--demo" ] && DEMO=yes
done

if [ "$DEMO" = no ] && [ ! -f cluster_profile.json ]; then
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
if [ "$DEMO" = no ] && [ ! -f cluster_profile.json ]; then
  fail "There is no cluster_profile.json, so the console has nothing to show.
Run this file again when you want to set the machine up, or read START_HERE.md.
To look at the console with no cluster at all, run:  ./plain-console.sh --demo"
fi

if [ "$DEMO" = yes ]; then
  echo "Starting in DEMO MODE: no cluster, fixture data, nothing can be submitted."
fi
echo "Starting the console. The browser opens on its own."
echo "Keep this window open while you use it. Press Ctrl+C here to stop."
echo
ui/.venv/bin/python ui/server.py "$@"
echo
echo "The console has stopped. You can close this window."

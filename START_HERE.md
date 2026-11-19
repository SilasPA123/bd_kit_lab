# START HERE

This folder is the **pipeline_plain lab kit**: a protein-design toolbox for the Duke DCC cluster. You operate it
through Claude Code, and it comes with a local console (a web page on your own machine) for your runs, their outputs
and what each tool needs.

## What you need before you start

- A Duke NetID with access to the DCC cluster and the `dhvi-gpu` partition
- Python 3.9 or newer and OpenSSH (Windows 10/11, macOS and Linux have both)
- Claude Code installed
- A GitHub account that has been given access to the repository (it is private; ask Silas)

## 1. Get the folder

The kit lives at **https://github.com/SilasPA123/pipeline_plain_labkit** (private). Clone it, do not download a zip:
cloning is what lets you get later versions with `git pull`.

    gh auth login                                        # once per computer, opens the browser
    gh repo clone SilasPA123/pipeline_plain_labkit       # or: git clone https://github.com/SilasPA123/pipeline_plain_labkit.git

GitHub Desktop does the same thing with buttons: File, Clone repository, pick `pipeline_plain_labkit`, choose where it
goes. Put it somewhere permanent (for example `C:\Users\<you>\PipelinePlain` or `~/PipelinePlain`), not in Downloads,
and avoid paths with spaces.

## 2. Set it up

Open a terminal in that folder, start Claude Code (`claude`) and tell it:

> Read CLAUDE_SETUP_PROMPT.md and set up this machine for me.

Claude checks your Python and SSH, asks for your NetID and a cluster directory you can write to, creates your personal
profile, finds out which tools you can actually use, runs one tiny test job and leaves notes for later sessions. It asks
before anything that writes on the cluster. You will need your Duke password and Duo once, to install your SSH key.

## 3. Open the console (optional, but it is the nice part)

Double-click the launcher for your system:

| System | File |
|---|---|
| Windows | `Plain Console.bat` |
| macOS | `plain-console.command` |
| Linux | `plain-console.sh` |

The first run builds a small virtual environment inside this folder (about a minute, needs the internet). After that it
opens `http://127.0.0.1:8765` in your browser: your runs with their logs, the outputs and parsed results, a Tools screen
that tells you why a tool will not run and what to do about it, and a New run form that shows the exact job script,
checks it against the cluster and can submit it. Keep the terminal window open while you use it; closing it stops the
console. It listens on your own machine only.

If you would rather have a console that cannot submit anything, start it with `--read-only`.

## Files

| File | Purpose |
|---|---|
| `CLAUDE_SETUP_PROMPT.md` | One-time setup instructions that Claude follows |
| `docs/PIPELINE_GUIDE.md` | Plain-language explanation: architecture, the API, how to launch runs with Claude |
| `CLAUDE.md` | Rules and context Claude loads automatically every session in this folder |
| `tests/run_tests.py` | The test suite, and it tells you what did NOT run |

## Updating

`git pull` in this folder. Your `cluster_profile.json`, `projects/`, `outputs/` and `ui/.venv` are yours and are not
tracked, so a pull never touches them.

The kit contains no data from anyone's projects, no keys and no personal settings. Two tool paths are deliberately empty
because they belong to other people's installs; the setup explains what to ask for. Your own profile
(`cluster_profile.json`) is created locally and is not meant to be shared.

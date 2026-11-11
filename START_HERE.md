# START HERE

This folder is the **pipeline_plain lab kit**: a protein-design toolbox for the Duke DCC cluster that you operate through
Claude Code, with a read-only API to follow your runs and outputs.

## Three steps

1. Get this folder onto your computer in a permanent place (for example `C:\Users\<you>\PipelinePlain` or
   `~/PipelinePlain`; avoid paths with spaces). Either clone the private repository you were given access to
   (`git clone https://github.com/SilasPA123/plain-labkit.git <folder>`) or use the bootstrap prompt you were sent.
2. Open a terminal in that folder and start Claude Code (`claude`).
3. Tell it:

   > Read CLAUDE_SETUP_PROMPT.md and set up this machine for me.

Claude will check your Python and SSH, ask for your NetID and a cluster directory you can write to, create your personal
profile, find out which tools you can use, run one tiny test job, and leave notes for later sessions. It asks before anything
that writes on the cluster. You will need your Duke password and Duo once, to install your SSH key.

## What you need before you start

- A Duke NetID with access to the DCC cluster and the `dhvi-gpu` partition
- Python 3.9 or newer and OpenSSH (Windows 10/11, macOS and Linux have it)
- Claude Code installed

## Files

| File | Purpose |
|---|---|
| `CLAUDE_SETUP_PROMPT.md` | One-time setup instructions that Claude follows |
| `docs/PIPELINE_GUIDE.md` | Plain-language explanation: architecture, the API, how to launch runs with Claude |
| `CLAUDE.md` | Rules and context Claude loads automatically every session in this folder |

Kit built 2026-11-11. It contains no data from anyone's projects, no keys, and no personal settings. Your own profile
(`cluster_profile.json`) is created locally and is never meant to be shared.

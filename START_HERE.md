# START HERE

This folder is **bd_kit_lab**, the lab kit: a protein-design toolbox for the Duke DCC cluster. You operate it
through a local console (a web page on your own machine) that shows your runs, their outputs and what each tool needs,
or from the command line with `launch.py`.

## What you need before you start

- A Duke NetID with access to the DCC cluster and the `dhvi-gpu` partition
- OpenSSH, which Windows 10 and 11, macOS and Linux all ship with
- Python 3.9 or newer. macOS and Linux normally have it; Windows does not. You do not have to
  install it yourself: the launcher checks, and offers to install it for you if it is missing
- A GitHub account that has been given access to the repository (it is private; ask Silas).
  [README.md](README.md) has the whole route, including what to do when a sign-in or a clone fails

You do NOT need Claude Code. The setup and the console both work without it. If you do have it, there is
a second path below that uses it.

## 1. Get the folder

The kit lives at **https://github.com/SilasPA123/bd_kit_lab** (private). Either route works, and the
zip is fine: nothing in the kit needs git to run, and the setup and the console never call it.

**Download ZIP** (the green Code button, then Download ZIP) is the shortest way in, and it is the right
one if you do not already have git working. Windows extracts it as `bd_kit_lab-main\bd_kit_lab-main`:
move the inner folder somewhere permanent and **rename it `bd_kit_lab`** (see below for why the name
matters; the setup also offers to do the right thing if you leave the `-main` on). Updating later means
downloading again, which is one more step than a pull: see Updating.

**Clone** gives you `git pull` for later versions, and the folder is already named correctly.

    git clone https://github.com/SilasPA123/bd_kit_lab.git

On Windows and macOS that opens a browser window once, you sign in to GitHub, and it is done. GitHub Desktop does the
same thing with buttons: File, Clone repository, pick `bd_kit_lab`, choose where it goes. Put it somewhere
permanent, and **keep the folder named `bd_kit_lab`**: the setup turns the folder's name
into the name of your own directory on the cluster. For example `C:\Users\<you>\bd_kit_lab` or `~/bd_kit_lab`, not in Downloads,
and avoid paths with spaces.

If the clone or the sign-in fails, or you are on Linux with no browser helper, **[README.md](README.md) has every
route**: installing git, ssh keys, a token, GitHub Desktop, and the error messages one by one. You do not need the
`gh` command for any of it.

**If you cloned this before 2026-11-22**, when the repo was called `pipeline_plain_labkit`: close the
console, rename the folder to `bd_kit_lab`, and run `python setup.py` again. The old URL still works
because GitHub redirects it, so nothing failed loudly, but the folder's name is what names your
directory on the cluster, and the setup wrote the old one there.

## 2. Double-click the launcher

| System | File |
|---|---|
| Windows | `Plain Console.bat` |
| macOS | `plain-console.command` |
| Linux | `plain-console.sh` |

**On macOS, the first double-click is usually refused, and that is not a fault in the kit.** Anything
downloaded from the internet carries a quarantine flag, so Gatekeeper stops it with *"cannot be opened
because it is from an unidentified developer"* or *"Apple could not verify that it is free of malware"*.
Two ways past it, both fine:

- **right-click** (or Control-click) `plain-console.command`, choose **Open**, and confirm once. macOS
  remembers that file from then on. If the dialog only offers Cancel, open System Settings, Privacy &
  Security, scroll to the bottom and click **Open Anyway**, then double-click again.
- or open **Terminal**, `cd` to this folder, and run `bash plain-console.sh`. Launching a script through
  an interpreter yourself is not a Gatekeeper event at all, so nothing is refused and nothing needs
  confirming. This is the route to use if the double-click does anything odd, like opening the file in a
  text editor (which means the file lost its executable bit: `chmod +x plain-console.command` fixes it).

If you would rather do it once for the whole folder than per file, this clears the download flag from
everything in it and makes both launchers executable. Read it before you run it: it is removing a macOS
protection from this folder, which is reasonable for a folder you chose to download and not something to
do to a folder you did not.

    cd ~/Downloads/bd_kit_lab-main/bd_kit_lab-main        # wherever you put it
    xattr -dr com.apple.quarantine .
    chmod +x plain-console.command plain-console.sh
    bash plain-console.sh

A clone does not carry the quarantine flag, so none of this applies to one.

**One manual step on a Mac is unavoidable, by Apple's design.** A downloaded script cannot grant itself
permission to run, so no installer can remove that first right-click, Open. It is the macOS equivalent of
the Duo approval in step 3: one human action, once per machine.

**`Plain Console.bat` is the Windows one and does nothing on a Mac.** Double-clicking it opens it in a
text editor or nothing at all. The file for macOS is `plain-console.command`.

The first run checks that this computer has Python 3.9 or newer, and offers to install it if it does not. Then it
builds a small virtual environment inside this folder (about a minute, needs the internet), sees that the machine
is not set up for the cluster yet, and offers to do that too. Say yes. The setup is ten steps and takes about five minutes:

1. it checks Python, ssh and scp on this computer;
2. it asks for your NetID;
3. it makes key-based ssh work. When it asks which private key to use, **press Enter**: the default is the usual
   place, `~/.ssh/id_ed25519`, and if there is no key there it offers to create one. A key belongs to one computer,
   so do not copy the private half from another machine; your cluster account can hold any number of public keys.
   If your key is not registered yet, it prints the public half and tells you where to paste it: Duke's account
   self-service page, <https://idms-web-selfservice.oit.duke.edu/advanced>, under "Manage Your Public SSH Keys".
   That is the only place that counts; the DCC does not read `~/.ssh/authorized_keys`, it asks a Duke directory
   service for your keys. Only you can do it, because it needs your NetID password and a Duo approval, and no
   script should handle those. The step also checks which key the server actually accepted, because `ssh -i`
   offers your other keys as well;
4. it looks at what you can write to on the cluster, read-only, and lets you choose where your runs will live;
5. it writes your profile, `cluster_profile.json`, on this computer;
6. it creates your directories on the cluster, after showing you exactly which ones;
7. it copies the job scripts into your own directory on the cluster;
8. it copies the small CPU utilities into your own space, because the lab's copies are not executable by you;
9. it tests every tool path as your account and tells you what you can use, what you cannot, and what to ask for;
10. it offers one tiny test job, so you know the whole chain works.

Everything that writes on the cluster is described first and asks you. You can stop at any point and run it again:
`python setup.py`.

### Looking at the console before any of that

If you would rather see what this is before setting anything up, start the launcher with `--demo`:

| System | Command |
|---|---|
| Windows | `"Plain Console.bat" --demo` in a terminal opened in this folder |
| macOS | `./plain-console.command --demo` |
| Linux | `./plain-console.sh --demo` |

That needs no NetID, no key and no setup at all. The console opens with made-up jobs, logs and results, and a red
banner at the top saying so. Everything you build in it is real: the parameters, the checks and the exact job
script come from the same code a real run uses. Only the answers that would have come from the cluster are
invented, and nothing can be submitted from a demo.

## 3. Open the console

Double-click the same launcher again:

| System | File |
|---|---|
| Windows | `Plain Console.bat` |
| macOS | `plain-console.command` |
| Linux | `plain-console.sh` |

The first run builds a small virtual environment inside this folder (about a minute, needs the internet). After that it
opens the console in your browser (a `http://127.0.0.1:8765/?t=...` link, see the note just below): your runs with their logs, the outputs and parsed results, a Tools screen
that tells you why a tool will not run and what to do about it, and a New run form that shows the exact job script,
checks it against the cluster and can submit it. The Pipeline tab is where a whole funnel is built: describe the binder
once (target, chain, range, hotspots, length) and each tool is given that description in its own spelling, then pick
what does the three steps every funnel has, backbone generation, sequence design and structure validation, and add the
filters between them. The filters are the point: generation is cheap and prediction is not, so a hotspot check after
the backbones and a confidence gate after a cheap fold are what decide where the expensive runs go. Each step is its
own job, waiting for the one before it, and the flowchart shows what each one does and what joins it to its neighbours
before anything is sent. The presets start you from a funnel this group already runs, filters and thresholds included,
and each one says what it does NOT do. Anywhere a
structure is asked for you can type an accession instead of finding the file: `5DJT` downloads that PDB entry,
`P01375` downloads the AlphaFold model, and the console then tells you which chains it has so you can pick the right
one. Keep the terminal
window open while you use it; closing it stops the console. It listens on your own machine only.

If you would rather have a console that cannot submit anything, start it with `--read-only`.

## If you do have Claude Code

Open a terminal in this folder, start it (`claude`) and say:

> Read CLAUDE_SETUP_PROMPT.md and set up this machine for me.

It does the same nine things, but it can also look at whatever goes wrong, explain it and work around it, and it leaves
itself notes for later sessions. Afterwards you can describe a design problem in words and it will pick the tools, write
the inputs and run them for you. The console works either way.

## Files

| File | Purpose |
|---|---|
| `CLAUDE_SETUP_PROMPT.md` | One-time setup instructions that Claude follows |
| `docs/PIPELINE_GUIDE.md` | Plain-language explanation: architecture, the API, how to launch runs with Claude |
| `CLAUDE.md` | Rules and context Claude loads automatically every session in this folder |
| `tests/run_tests.py` | The test suite, and it tells you what did NOT run |

## Updating

**If you cloned:** `git pull` in this folder. Your `cluster_profile.json`, `projects/`, `outputs/` and `ui/.venv`
are yours and are not tracked, so a pull never touches them.

**If you downloaded the zip:** download it again and extract it next to the old folder, then copy these
across from the old one, because a fresh zip does not have them:

| Carry this across | What it is |
|---|---|
| `cluster_profile.json` | your profile: NetID, key, your directories. Without it the setup runs again |
| `projects/` | your own work |
| `outputs/` | what you downloaded from the cluster |
| `uploads/` | targets and configs you built or fetched, saved configs included |

Then delete the old folder, or rename it, so you do not open the wrong one. `ui/.venv` is not worth
copying: the launcher rebuilds it on the first run, in about a minute. `setup.log` and `audit.log` are
records of what you did on the old copy and are not needed by the new one.

The kit contains no data from anyone's projects, no keys and no personal settings. Two tool paths are deliberately empty
because they belong to other people's installs; the setup explains what to ask for. Your own profile
(`cluster_profile.json`) is created locally and is not meant to be shared.

### If the console page says it needs the session link

The address alone, `http://127.0.0.1:8765`, answers **401 this page needs the session link**. That is
deliberate. The link the console prints carries a one-time token, and that token is what lets the
page do anything; anything that can merely reach the port must not be handed it. The launcher opens
the right link for you, so you only meet this if you closed the tab and typed the address by hand.

**What to do:** go back to the window the console is running in and copy the link it printed, the one
with `?t=` in it. The first visit remembers it, so after that plain reloads work until you restart
the console. Each start of the console prints a new link; the old one stops working.

**Why it is not just belt and braces:** on your own laptop it changes little. The console can also be
run ON the cluster, where the machine is shared with everyone else logged into the login node, and
there a page that handed out its token would let someone else submit jobs under your NetID. One rule
for both, so there is nothing to remember.

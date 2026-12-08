#!/usr/bin/env python3
"""Set this computer up for the Duke DCC cluster. Standard library only, no Claude needed.

Ten steps, in order: check the local tools, ask for your NetID, get key-based ssh working, look at
what you can write to on the cluster, write your profile, create your directories, copy the job
scripts across, copy the small CPU utilities into your own space, find out which tools you can
actually use, and (optional) run one tiny test job.

    python setup.py

Everything that would WRITE on the cluster is described first and asks you before it happens, and it
says which side it happens on. Reading is never asked about. One step cannot be automated at all:
installing your public key needs your Duke password and a Duo prompt, so the script prints the exact
command and waits while you run it yourself in another window.

Run it again whenever you want: it offers to keep or replace what is already there.
"""
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROFILE = ROOT / "cluster_profile.json"
NETID = re.compile(r"^[a-z][a-z0-9]{1,15}$")
PATH_OK = re.compile(r"^/[A-Za-z0-9._/@+-]+$")
WINDOWS = os.name == "nt"
STEPS = 10

#: The login node's OWN host keys, so a brand new machine has something to trust.
#: Every ssh call in this kit runs with BatchMode=yes, and BatchMode cannot ask "are you sure you
#: want to continue connecting (yes/no)?", so on a machine with no known_hosts entry ssh refuses
#: with "Host key verification failed." BEFORE it ever offers your key. That reads exactly like a
#: rejected key, which is how a second machine spent an evening re-registering a key that had been
#: correct the whole time. Taken on 2026-12-08 from three ssh-keyscan calls that agreed with each
#: other and with a machine that had been connecting since 2026-06-30.
HOST_KEYS = {
    "dcc-login.oit.duke.edu": {
        "SHA256:H6MC2Mr6OyPT31+RiJaHA6cXwq1Bbl+UNQyz/hZmQgA": "ed25519",
        "SHA256:7RrLpUJew15D1Iij0i9io6XF3RY2LEFxZi67Ep1SlbY": "rsa",
        "SHA256:A2PYo1Bsm40s6NnaVRO0htdxY2zZiFkPnnQhcL3Fu7g": "ecdsa",
    },
}


# ----------------------------------------------------------------- talking to the person
#: Everything this wizard says also goes in here. A console window that closes takes its scrollback
#: with it, and on Windows `pause` does not wait when stdin is at end of file, so the one run that
#: failed is the one nobody can read. Reported 2026-12-08: "quando eu dou enter ele so fecha".
LOG = ROOT / "setup.log"


def record(line):
    try:
        with open(str(LOG), "a", encoding="utf-8", errors="replace", newline="\n") as fh:
            fh.write(line + "\n")
    except OSError:
        pass          # a log that cannot be written must never be the reason the setup fails


def say(msg=""):
    print(msg, flush=True)
    record(msg)


def step(n, title):
    say()
    say("=" * 72)
    say("Step %d of %d: %s" % (n, STEPS, title))
    say("=" * 72)


def stop(msg):
    say()
    say("Stopped: %s" % msg)
    say("Nothing was left half-done on the cluster. Fix this and run `python setup.py` again.")
    say()
    say("All of this, and what each command answered, is in %s" % LOG)
    say("If you cannot tell what went wrong, send that file to whoever maintains the kit.")
    sys.exit(1)


def ask(question, default=""):
    suffix = " [%s]: " % default if default else ": "
    while True:
        try:
            answer = input(question + suffix).strip()
        except EOFError:
            record(question + suffix + "   <no terminal to read from>")
            stop("no answer given (the script needs a terminal it can read from)")
        record("%s%s%s" % (question, suffix, answer or ("[%s]" % default)))
        if answer or default:
            return answer or default


def confirm(question, default=True):
    """Every cluster write goes through here. The question always names what will be created."""
    hint = "[Y/n]" if default else "[y/N]"
    try:
        answer = input("%s %s " % (question, hint)).strip().lower()
    except EOFError:
        record("%s %s   <no terminal to read from>" % (question, hint))
        stop("no answer given")
    record("%s %s %s" % (question, hint, answer or ("[%s]" % ("y" if default else "n"))))
    if not answer:
        return default
    return answer.startswith("y")


# ----------------------------------------------------------------- running things
def outcome(what, r):
    """What a command answered, in the log only. Not printed: most of it is noise on screen and
    every bit of it is what a failure needs. No private key is ever an argument or an output here."""
    record("    [%s] rc=%s" % (what, getattr(r, "returncode", "?")))
    for name in ("stdout", "stderr"):
        text = (getattr(r, name, "") or "").strip()
        if text:
            for line in text.splitlines()[-15:]:
                record("    [%s] %s" % (name, line))
    return r


def local(cmd, capture=True, timeout=None):
    """Run a LOCAL command, printing it first so nothing happens that was not shown."""
    say("  $ %s" % " ".join(cmd))
    try:
        return outcome("local", subprocess.run(cmd, capture_output=capture, text=True,
                                               timeout=timeout))
    except FileNotFoundError:
        record("    [local] %s is not on PATH" % cmd[0])
        stop("%s is not on your PATH, and this step needs it. On Windows 10 and 11 it comes with\n"
             "the 'OpenSSH Client' optional feature: Settings, Apps, Optional features." % cmd[0])


def ssh_read(netid, key, host, remote, timeout=60, verbose=False):
    """A read-only command on the login node. BatchMode means it never waits for a password."""
    cmd = ["ssh"] + (["-v"] if verbose else [])
    if key:
        cmd += ["-i", os.path.expanduser(key)]
    cmd += ["-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "%s@%s" % (netid, host), remote]
    record("    $ %s" % " ".join(cmd))
    try:
        return outcome("ssh", subprocess.run(cmd, capture_output=True, text=True, timeout=timeout))
    except subprocess.TimeoutExpired:
        record("    [ssh] timed out after %ss" % timeout)
        return subprocess.CompletedProcess(cmd, 255, "", "timed out after %ss" % timeout)


#: Where ssh looks when nobody tells it which key to use.
DEFAULT_KEYS = ("~/.ssh/id_ed25519", "~/.ssh/id_ecdsa", "~/.ssh/id_rsa")


def fingerprint(path):
    r = subprocess.run(["ssh-keygen", "-lf", str(os.path.expanduser(str(path)))],
                       capture_output=True, text=True)
    return next((t for t in (r.stdout or "").split() if t.startswith("SHA256:")), "")


def accepted_fingerprint(netid, key, host):
    """Which key the server actually took.

    `-i` ADDS an identity, it does not restrict to it: an `IdentityFile` in ~/.ssh/config and the
    default ~/.ssh/id_* files are offered too, and `IdentitiesOnly=yes` still keeps the ones the
    config names. So a connection that succeeds does NOT prove the chosen key works. Without this
    check the wizard could create a key, never tell the person to install it, report success on a
    different key, and then write a profile naming a key that authenticates nothing.
    """
    r = ssh_read(netid, key, host, "true", timeout=45, verbose=True)
    for line in reversed((r.stderr or "").splitlines()):
        if "Server accepts key:" in line:
            return next((t for t in line.split() if t.startswith("SHA256:")), "")
    return ""


def host_is_known(host):
    """True when known_hosts already holds a key for this host.

    `ssh-keygen -F` and not a text search: known_hosts may be HASHED, in which case the hostname is
    not in the file as text and reading it ourselves would answer "unknown" about a host we trust.
    It exits 0 either way, so the answer is whether it printed a key line.
    """
    r = subprocess.run(["ssh-keygen", "-F", host], capture_output=True, text=True)
    return any(ln.strip() and not ln.startswith("#") for ln in (r.stdout or "").splitlines())


#: Seconds to wait for a connection. The same 20 as the `ConnectTimeout=20` every ssh call here
#: uses, and not less: on the second machine ssh DID reach the login node (it got far enough to
#: refuse the host key) while `ssh-keyscan -T 10` reported no answer at all, so a probe that gives
#: up sooner than ssh does can report a problem ssh does not have.
WAIT = 20


def reach(host, port=22):
    """WHY the host did not answer, because the three causes need three different actions and
    "did not answer" sent everyone to the Duke VPN, including the person whose DNS is broken and
    the person whose own network blocks port 22. The VPN was never required: this machine reaches
    the login node from a home Wi-Fi at 192.168.1.185 with no VPN adapter at all (2026-12-08)."""
    try:
        ip = socket.gethostbyname(host)
    except OSError as e:
        return False, ("the name %s does not resolve on this computer (%s). That is this\n"
                       "  machine's network or DNS, not the cluster: nothing was even looked up."
                       % (host, e))
    try:
        s = socket.create_connection((ip, port), timeout=WAIT)
        s.close()
    except OSError as e:
        return False, ("%s is %s, and it did not accept a connection on port %d: %s.\n"
                       "  The login node takes ssh from the open internet: measured 2026-12-08\n"
                       "  from an ordinary home Wi-Fi with no VPN of any kind. So this is almost\n"
                       "  certainly THIS machine or THIS network, not Duke. The usual causes are\n"
                       "  a firewall or an antivirus blocking outbound port %d, and a guest,\n"
                       "  hotel or company network that blocks it for everyone. A phone hotspot\n"
                       "  is the quickest way to tell which. The Duke VPN also gets past it, but\n"
                       "  it is a way around the block and not something the cluster requires."
                       % (host, ip, port, e, port))
    return True, "%s is %s and it answers on port %d" % (host, ip, port)


def scan_host_keys(host):
    """Ask the host for its public keys. Reading only, and it needs no account and no key."""
    r = local(["ssh-keyscan", "-T", str(WAIT), host])
    out = []
    for ln in (r.stdout or "").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        f = subprocess.run(["ssh-keygen", "-lf", "-"], input=ln + "\n",
                           capture_output=True, text=True)
        fp = next((x for x in (f.stdout or "").split() if x.startswith("SHA256:")), "")
        out.append((ln, fp))
    return out


def learn_host_key(host):
    """Put the login node's own key in known_hosts, so a BatchMode ssh can connect at all.

    The fingerprints shipped in HOST_KEYS are the trust anchor: a fresh machine has none of its own,
    and `StrictHostKeyChecking=accept-new` would trust whatever answers. These came over git, from a
    machine that had been connecting for months, so what answers can be CHECKED instead of assumed.
    """
    if host_is_known(host):
        say("  host key    already in your known_hosts")
        return True
    say()
    say("This computer has never connected to %s, so it does not know the" % host)
    say("server's own key yet. The toolbox never answers questions for you (BatchMode), so an")
    say("unknown server is a refusal and not a prompt: that is the 'Host key verification failed'")
    say("message, and it happens BEFORE your key is offered. Nothing is wrong with your key.")
    found = scan_host_keys(host)
    if not found:
        say()
        ok, why = reach(host)
        say("  %s did not send its keys. Checking the plain network instead:" % host)
        say("  %s" % why)
        if ok:
            say()
            say("  So the machine IS reachable and ssh-keyscan still got nothing. That is unusual:")
            say("  something between here and there lets a connection open and does not let ssh")
            say("  speak. A proxy, an antivirus that inspects traffic, or a firewall that allows")
            say("  the port and then cuts the session. Show setup.log to the lab.")
        return False
    pinned = HOST_KEYS.get(host, {})
    say()
    say("  What it answered with:")
    for _ln, fp in found:
        if fp in pinned:
            say("    %s  %s, the key shipped with this kit" % (fp, pinned[fp]))
        else:
            say("    %s  NOT one of the keys shipped with this kit" % fp)
    strange = [fp for _ln, fp in found if fp not in pinned]
    if pinned and not strange:
        say()
        say("  Every key matches, so this is the server this kit was built against.")
    elif pinned:
        say()
        say("  Careful. A key here is not the one this kit knows. Either Duke OIT replaced the")
        say("  server's key, or something is answering in its place. Do not guess: ask the lab or")
        say("  check with OIT first. Saying yes now trusts whatever answered.")
        if not confirm("  Trust what answered anyway?", False):
            return False
    else:
        say()
        say("  This kit ships no keys for %s, so there is nothing to check them against." % host)
        if not confirm("  Trust these keys?", False):
            return False
    ssh_dir = Path(os.path.expanduser("~/.ssh"))
    ssh_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(str(ssh_dir), 0o700)
    except OSError:
        pass
    known = ssh_dir / "known_hosts"
    # Appended, never written over: this file holds every other host this computer trusts.
    with open(str(known), "a", encoding="utf-8", newline="\n") as fh:
        for ln, _fp in found:
            fh.write(ln + "\n")
    try:
        os.chmod(str(known), 0o600)
    except OSError:
        pass
    say("  Added %d keys to %s" % (len(found), known))
    return True


# ----------------------------------------------------------------- the steps
def python_install_line():
    """The one command that installs a current Python on THIS machine, or "" if we cannot tell.

    Only the manager the machine actually has is offered: being told to run brew on Fedora, or apt
    on a Mac, is worse than being told nothing. The launcher scripts choose the same way, so the
    two never disagree.
    """
    if sys.platform == "win32":
        return "winget install --id Python.Python.3.12 -e" if shutil.which("winget") else ""
    for exe, line in (("brew", "brew install python@3.12"),
                      ("apt-get", "sudo apt-get update && sudo apt-get install -y python3 python3-venv"),
                      ("dnf", "sudo dnf install -y python3"),
                      ("pacman", "sudo pacman -S --noconfirm python")):
        if shutil.which(exe):
            return line
    return ""


def step1_local_tools():
    step(1, "Local checks (nothing leaves this computer)")
    if sys.version_info < (3, 9):
        # This cannot install it for you: you are already inside the interpreter that is too old.
        # So it hands over the exact line and gets out of the way.
        line = python_install_line()
        if line:
            how = "Install a newer one with:\n\n    %s\n\n" % line
        else:
            how = "Install a newer one from https://www.python.org/downloads/\n"
        stop("this is Python %d.%d, and the toolbox needs 3.9 or newer.\n%s"
             "Then run the launcher again (Plain Console.bat, plain-console.command or"
             " plain-console.sh), which will use the new one."
             % (sys.version_info[:2] + (how,)))
    say("  kit         %s" % version())
    say("  Python %d.%d.%d  ok" % sys.version_info[:3])
    say("  %-11s %s" % ("running", sys.executable))
    # The console needs a virtual environment, and on Debian and Ubuntu the machinery for that is a
    # separate package. Otherwise the failure appears much later as "ensurepip is not available",
    # which reads like a bug in the kit. A warning, not a stop: the setup itself does not need it.
    try:
        import ensurepip                                            # noqa: F401
    except ImportError:
        say("  venv        MISSING. This Python cannot create virtual environments, so the console")
        say("              will not start. On Debian or Ubuntu: sudo apt-get install -y python3-venv")
    for exe, why in (("ssh", "to reach the cluster"), ("scp", "to copy files"),
                     ("ssh-keygen", "to create your key"),
                     ("ssh-keyscan", "to learn the cluster's own key")):
        found = shutil.which(exe)
        if not found:
            stop("%s was not found on your PATH, and it is needed %s.\n"
                 "Windows 10 and 11: Settings, Apps, Optional features, add 'OpenSSH Client'.\n"
                 "macOS and Linux: it is normally already installed." % (exe, why))
        say("  %-11s %s" % (exe, found))
    if not (ROOT / "site_profile.json").exists():
        stop("site_profile.json is missing, so this is not a complete copy of the kit")


def step2_netid():
    step(2, "Who you are")
    say("Your Duke NetID is the name you log in with, lower case, letters then digits (like abc12).")
    while True:
        netid = ask("NetID").lower()
        if NETID.match(netid):
            return netid
        say("  That does not look like a NetID. Expected lower-case letters and digits, e.g. abc12.")


def step3_ssh(netid, host):
    step(3, "Key-based ssh to %s" % host)
    say("The toolbox never types a password: it uses an ssh key. This step makes sure yours works.")
    default_key = "~/.ssh/id_ed25519"
    say()
    say("If you do not know whether you have a key, press Enter and let this find out. The usual")
    say("place is %s, which on this computer means" % default_key)
    # normpath, or Windows shows C:\Users\you/.ssh/id_ed25519 and the reader doubts the path
    say("  %s" % os.path.normpath(os.path.expanduser(default_key)))
    say("and if there is nothing there, the next question offers to create one for you.")
    say()
    say("A key belongs to one computer. Do NOT copy the private half from another machine: your")
    say("cluster account can hold any number of public keys, so a new computer gets a new key.")
    key = ask("Private key to use (Enter for the usual place)", default_key)
    expanded = Path(os.path.expanduser(key))
    if not expanded.exists():
        say()
        say("There is no key at %s." % expanded)
        say("A key with NO passphrase is simplest, and it is what the toolbox expects: every call runs")
        say("without a prompt. A key WITH a passphrase works only while an ssh-agent holds it, and")
        say("every command fails when it does not.")
        if not confirm("Create a new ed25519 key with no passphrase at %s?" % expanded, True):
            stop("no key to use. Create one yourself and run setup again.")
        expanded.parent.mkdir(parents=True, exist_ok=True)
        r = local(["ssh-keygen", "-t", "ed25519", "-f", str(expanded), "-N", "", "-C",
                   "%s@%s" % (netid, platform.node())], capture=False)
        if r.returncode or not expanded.exists():
            stop("ssh-keygen failed")
        say("  Created. The private half stays on this computer and is never shown, copied or sent.")

    say()
    if not learn_host_key(host):
        stop("this computer cannot recognise the server yet, so no key can be tested here.\n"
             "Your key is not the problem and registering it again will not help.")

    for attempt in range(1, 4):
        say()
        say("Testing the connection (read-only)...")
        r = ssh_read(netid, key, host, "echo CONNECTED; hostname", timeout=45)
        if r.returncode == 0 and "CONNECTED" in r.stdout:
            say("  Connected to %s" % r.stdout.split()[-1])
            chosen, used = fingerprint(expanded), accepted_fingerprint(netid, key, host)
            if not (chosen and used) or chosen == used:
                return key
            other = next((c for c in DEFAULT_KEYS if fingerprint(c) == used), "")
            say()
            say("  Careful: the server accepted a DIFFERENT key, not the one you chose.")
            say("  ssh also offers the keys named in ~/.ssh/config and the default ~/.ssh/id_*, so")
            say("  this connection does not prove %s works." % expanded)
            if other:
                say("  The key it accepted is %s." % other)
                if confirm("  Use that one in your profile?", True):
                    return other
            else:
                say("  It is not one of %s, so it comes from your ~/.ssh/config." % ", ".join(DEFAULT_KEYS))
                say("  Either install the key you chose, or run setup again naming the one that works.")
                if confirm("  Keep going with %s in your profile anyway?" % expanded, False):
                    return key
            say()
            say("  Register the key you chose, then. The page and the key are below.")
        else:
            why = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["no answer"]
            say("  Not yet: %s" % why[0])
            low = ((r.stderr or "") + (r.stdout or "")).lower()
            # This one is about the SERVER's key, not yours, and the key portal below cannot touch
            # it. Saying "register your key" here sends someone to do the one thing that cannot help.
            if "host key verification failed" in low or "identification has changed" in low:
                stop("that message is about the SERVER's key, not yours. ssh will not talk to a\n"
                     "host it cannot recognise, and registering your key again cannot change it.\n"
                     "Run `ssh-keygen -R %s` to forget what is stored for it, then run\n"
                     "setup again, which will fetch the key and check it for you." % host)
            if "denied" not in (r.stderr or "").lower() and "Connection" in (r.stderr or ""):
                stop("the cluster did not answer at all, which is this machine or this network "
                     "and not your key:\nthe login node answers ssh from the open internet. Try "
                     "another network or a phone hotspot (the\nDuke VPN works too, as a way around "
                     "a block rather than a requirement), then run setup\nagain. Do not keep "
                     "retrying on this one.")
        if attempt == 3:
            stop("ssh still does not work with the key you chose. Ask someone in the lab to look at "
                 "it with you.")
        say()
        say("Your PUBLIC key has to be registered with your DUKE ACCOUNT, on a web page.")
        say("Not on the cluster: its sshd asks a Duke directory service for your keys")
        say("(AuthorizedKeysCommand -> ldap-authkey.sh -> idms-authdir.oit.duke.edu), and the two")
        say("file paths it would otherwise read are /var/lib/ssh/<netid>/ and /<netid>/.ssh/, which")
        say("no ordinary user can create. So appending to ~/.ssh/authorized_keys does nothing here.")
        say()
        say("Only you can do this: it needs your NetID password and a Duo approval, which this")
        say("script must not handle.")
        say()
        say("  1. Open  https://idms-web-selfservice.oit.duke.edu/advanced  and sign in.")
        say("  2. Find 'Manage Your Public SSH Keys', then 'See More about SSH keys'.")
        say("  3. Paste the line below into the new-key box and click 'Add Key'.")
        say()
        pub = Path(str(expanded) + ".pub")
        if pub.exists():
            text = pub.read_text(encoding="utf-8").strip()
            say("  %s" % text)
            say()
            fp = fingerprint(pub)
            if fp:
                say("  Its fingerprint, to recognise it on the page later: %s" % fp)
            # A convenience, not a step: this is the one moment the clipboard is certainly wanted.
            copier = "clip" if WINDOWS else ("pbcopy" if sys.platform == "darwin" else "")
            if copier and shutil.which(copier):
                try:
                    subprocess.run([copier], input=text.encode("utf-8"), check=True)
                    say("  Copied to your clipboard, so you can paste it straight into the page.")
                except (OSError, subprocess.SubprocessError):
                    pass
        else:
            say("  (the public half should be at %s.pub, and it is not there)" % expanded)
        say()
        say("The page may take a moment to reach the cluster, so if the next test still fails,")
        say("wait a little and let it try again.")
        say()
        ask("Press Enter here when the key is added", " ")


def step4_look(netid, key, host):
    step(4, "What you can write to on the cluster (read-only look)")
    say("Reading only: nothing is created in this step.")
    probe = (
        "echo HOME=$HOME; "
        "df -h $HOME 2>/dev/null | tail -1 | awk '{print \"HOMEFREE=\"$4\" of \"$2}'; "
        "for d in $HOME /hpc/group/*/%s /hpc/group/*/*/%s; do "
        "  [ -d \"$d\" ] && [ -w \"$d\" ] && echo \"CANWRITE=$d\"; done; "
        "[ -d /cwork/%s ] && echo SCRATCH=/cwork/%s || echo NOSCRATCH"
    ) % (netid, netid, netid, netid)
    r = ssh_read(netid, key, host, probe, timeout=90)
    if r.returncode:
        stop("the look failed: %s" % (r.stderr or r.stdout).strip()[:200])
    home, free, scratch, cands = "", "", "", []
    for line in r.stdout.splitlines():
        if line.startswith("HOME="):
            home = line[5:]
        elif line.startswith("HOMEFREE="):
            free = line[9:]
        elif line.startswith("CANWRITE="):
            cands.append(line[9:])
        elif line.startswith("SCRATCH="):
            scratch = line[8:]
    say("  Your home: %s%s" % (home, " (free: %s)" % free if free else ""))
    if not cands:
        cands = [home]
    say()
    say("Directories you can write to:")
    for i, d in enumerate(cands, 1):
        note = "  <- your home, only 25 GB" if d == home else ""
        say("  %d) %s%s" % (i, d, note))
    say()
    say("Runs, downloaded models and caches go in here and grow to tens of GB, so a lab or group")
    say("directory is better than your home if you have one.")
    choice = ask("Choose a number, or type a full path", "1" if cands else "")
    base = cands[int(choice) - 1] if choice.isdigit() and 1 <= int(choice) <= len(cands) else choice
    workdir = ask("Directory to use (a subfolder is fine)", base.rstrip("/") + "/plain")
    workdir = workdir.rstrip("/")
    if not PATH_OK.match(workdir):
        stop("that path has characters the job scripts cannot carry: %r" % workdir)
    if not scratch:
        say()
        say("You have no /cwork/%s. Scratch is fast temporary space some tools use." % netid)
        scratch_dir = ask("Scratch directory to use", workdir + "/scratch")
    else:
        scratch_dir = scratch + "/scratch/plain"
    return workdir, scratch_dir


#: What GitHub's "Download ZIP" adds to the folder name. The branch, not anything about the kit.
ZIP_SUFFIXES = ("-main", "-master")


def repo_dir_name():
    """(the folder's name, the name the cluster directory should have).

    The cluster directory is named after THIS FOLDER (`plain/profile.py:63`), which is right for a
    clone and wrong for a zip: GitHub's Download ZIP gives `bd_kit_lab-main`, nested twice, and that
    name would then be the directory `push` writes into and every document would be wrong about it.
    Seen on a second machine on 2026-12-08, running from
    `C:/Users/<user>/Downloads/bd_kit_lab-main/bd_kit_lab-main`.
    """
    name = ROOT.name
    for suffix in ZIP_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name, name[:-len(suffix)]
    return name, name


def step5_profile(netid, key, workdir, scratch_dir):
    step(5, "Your profile (a local file)")
    if PROFILE.exists():
        say("%s already exists." % PROFILE.name)
        if not confirm("Replace it?", False):
            stop("keeping the profile you have. Delete it yourself if you want a fresh one.")
    folder, clean = repo_dir_name()
    repo = None
    if clean != folder:
        # Not a question: `-main` is the git branch, added by GitHub's Download ZIP, and the only
        # right answer is the name without it. Someone who has never heard of a branch cannot judge
        # it, and `setup_profile.py --repo-dir` is there for the rare copy that wants its own
        # directory. So it is done, and said.
        repo = clean
        say()
        say("  This folder is called %s. The -main is the git branch, added by GitHub's" % folder)
        say("  Download ZIP, so your directory on the cluster is called %s, like the kit." % clean)
    import setup_profile
    prof = setup_profile.write_profile(netid, workdir, key, PROFILE, repo=repo)
    if prof["runs"]["scratch_dir"] != scratch_dir:
        prof["runs"]["scratch_dir"] = scratch_dir
        PROFILE.write_text(json.dumps(prof, indent=2) + "\n", encoding="utf-8")
    say("  wrote %s" % PROFILE)
    say("  user    %s" % prof["ssh"]["user"])
    say("  code    %s" % prof["ssh"]["remote_repo_dir"])
    say("  runs    %s" % prof["runs"]["base_dir"])
    say("  scratch %s" % prof["runs"]["scratch_dir"])
    say()
    say("This file is yours. It is not tracked by git and is not meant to be shared.")
    return prof


def step6_dirs(prof, netid, key, host):
    step(6, "Create your directories ON THE CLUSTER")
    runs, bins = prof["runs"]["base_dir"], prof["runs"]["local_bin_dir"]
    msa = prof["tools"]["af3"]["msa_cache_dir"]
    repo, scratch = prof["ssh"]["remote_repo_dir"], prof["runs"]["scratch_dir"]
    wanted = [runs, bins, msa, repo, scratch]
    say("This is the first thing that writes anything. On the cluster, it creates:")
    for d in wanted:
        say("  %s" % d)
    say("All of them are inside your own space. Nothing else is touched.")
    if not confirm("Create them?", True):
        stop("without these directories nothing can run")
    import shlex
    cmd = "mkdir -p " + " ".join(shlex.quote(d) for d in wanted) + " && echo MADE"
    r = ssh_read(netid, key, host, cmd, timeout=90)
    if r.returncode or "MADE" not in r.stdout:
        stop("mkdir failed: %s" % (r.stderr or r.stdout).strip()[:300])
    say("  Done.")


def step7_push():
    step(7, "Copy the job scripts to your directory ON THE CLUSTER")
    # Read from the profile rather than naming a directory: the cluster directory is this kit's
    # folder name, so a colleague who cloned into something else would be told the wrong path.
    dest = json.loads(PROFILE.read_text(encoding="utf-8"))["ssh"]["remote_repo_dir"]
    say("`launch.py push` copies this kit's scripts/ folder into %s on the cluster." % dest)
    say("It writes only inside your own space, and overwrites its own earlier copy.")
    if not confirm("Push them?", True):
        say("  Skipped. Tools that need those scripts will fail until you run `python launch.py push`.")
        return
    r = local([sys.executable, "launch.py", "push"], capture=False)
    if r.returncode:
        stop("push failed (see above)")


def step8_bin():
    step(8, "Copy the small CPU utilities into your own space")
    say("mmseqs, cd-hit and seqkit live on the shared filesystem, owned by another account and with no")
    say("execute bit, so nobody can run them where they are, and changing someone else's files is not")
    say("an option. `launch.py setup-bin` copies them (about 30 MB) into your own plain_bin directory")
    say("and makes the copies executable. It prints its plan first and writes nowhere else.")
    if not confirm("Copy them?", True):
        say("  Skipped. mmseqs2, cdhit and seqkit stay unusable until you run")
        say("  `python launch.py setup-bin --yes`.")
        return
    r = local([sys.executable, "launch.py", "setup-bin", "--yes"], capture=False)
    if r.returncode:
        say("  That failed (see above). The other tools are unaffected; the three CPU utilities are not")
        say("  usable until it works.")


def step9_health(prof):
    step(9, "Which tools can YOU use")
    say("Testing every path in your profile as your own account. Reading only, one connection.")
    sys.path.insert(0, str(ROOT))
    from plain import api
    from plain.transport import ReadOnlyTransport, SshTransport
    try:
        health = api.health(prof, ReadOnlyTransport(SshTransport(prof)))
    except Exception as exc:                            # noqa: BLE001  (shown, not swallowed)
        stop("the health check failed: %s" % exc)
    if not health["user_paths_ok"]:
        say("  WARNING: one of your own directories is not usable:")
        for p in health["user_paths"]:
            if p["status"] != "OK":
                say("    %s  %s" % (p["status"], p["path"]))
        stop("your working directory is not writable. Choose another one and run setup again.")

    tools = health["tools"]
    ok = sorted(n for n, t in tools.items() if t["status"] == "ok")
    bad = sorted(n for n, t in tools.items() if t["status"] not in ("ok", "unwired"))
    say()
    say("Usable right now (%d):" % len(ok))
    say("  " + ", ".join(ok))
    if bad:
        say()
        say("Not usable (%d), with what to do about each:" % len(bad))
        for n in bad:
            adv = tools[n].get("advice") or {}
            say("  %s (%s)" % (n, tools[n]["status"]))
            if adv.get("cause"):
                say("     why: %s" % adv["cause"])
            if adv.get("action"):
                say("     do:  %s" % adv["action"])
    report = ROOT / "docs" / "ACCESS_REPORT.md"
    lines = ["# What %s can use" % health["user"], "",
             "Written by `setup.py` on %s. Re-run `python plain_api.py health` for a fresh answer."
             % date.today().isoformat(), "",
             "| Tool | Status | Why | What to do |", "|---|---|---|---|"]
    for n in sorted(tools):
        t = tools[n]
        adv = t.get("advice") or {}
        lines.append("| `%s` | %s | %s | %s |"
                     % (n, t["status"], adv.get("cause", ""), adv.get("action", "")))
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    say()
    say("  Written to %s" % report)
    return health


def step10_smoke(prof):
    step(10, "One tiny test job (optional)")
    say("This submits a real job to the shared queue: seqkit counting the sequences in a 2 KB test")
    say("file, on a CPU node, a few seconds of work. It is the only way to know the whole chain")
    say("works end to end. You can say no and do it later.")
    if not confirm("Submit it?", False):
        say("  Skipped.")
        return
    r = local([sys.executable, "launch.py", "run", "seqkit", "--cpu",
               "-p", "infile=tests/smoke.fasta", "-p", "args=stats $IN",
               "--label", "setup_smoke", "--submit"], capture=True)
    out = (r.stdout or "") + (r.stderr or "")
    say(out.strip()[:500])
    if r.returncode or "Submitted batch job" not in out:
        say("  The job was not submitted. Nothing is broken on the cluster; read the message above.")
        return
    state_file = ROOT / ".last_run.json"
    run_dir = json.loads(state_file.read_text())["run_dir"] if state_file.exists() else None
    if not run_dir:
        say("  Submitted. Open the console to watch it.")
        return
    run_id = run_dir.rstrip("/").split("/")[-1]
    sys.path.insert(0, str(ROOT))
    from plain import api
    from plain.transport import ReadOnlyTransport, SshTransport
    transport = ReadOnlyTransport(SshTransport(prof))
    say()
    say("Waiting for it (up to 5 minutes). The queue is shared, so PENDING is normal.")
    last = ""
    for _ in range(20):
        time.sleep(15)
        try:
            runs = api.list_runs(prof, transport, days=1)
        except Exception:                               # noqa: BLE001  transient ssh hiccup
            continue
        mine = [r for r in runs if r.get("run_id") == run_id]
        state = (mine[0].get("state") if mine else "") or ""
        if state != last:
            say("  %s" % (state or "..."))
            last = state
        if state in ("COMPLETED", "FAILED", "CANCELLED", "TIMEOUT"):
            break
    try:
        log = api.tail_log(prof, transport, run_id).get("log", "")
    except Exception:                                   # noqa: BLE001
        log = ""
    if "finished rc=0" in log and "num_seqs" in log:
        say()
        say("  It worked. The job ran, wrote its output and exited cleanly.")
    else:
        say()
        say("  Not proven. Exit status alone is not success, and the log does not show the table yet.")
        say("  Open the console and read the log for %s." % run_id)


def main():
    say(__doc__.split("\n")[0])
    say()
    say("This asks before anything that writes on the cluster, and tells you which side each step")
    say("happens on. You can stop at any point with Ctrl+C and run it again later.")
    host = json.loads((ROOT / "site_profile.json").read_text())["ssh"]["host"]
    step1_local_tools()
    netid = step2_netid()
    key = step3_ssh(netid, host)
    workdir, scratch_dir = step4_look(netid, key, host)
    prof = step5_profile(netid, key, workdir, scratch_dir)
    step6_dirs(prof, netid, key, host)
    step7_push()
    step8_bin()
    # Health comes after the two copying steps on purpose: it then reports the state the person is
    # actually left in. Run before them it would list the CPU utilities as missing and immediately fix
    # them, which reads like a fault.
    step9_health(prof)
    step10_smoke(prof)
    say()
    say("=" * 72)
    say("Done. This computer is set up.")
    say("=" * 72)
    say("Start the console by double-clicking %s"
        % ("Plain Console.bat" if WINDOWS else
           "plain-console.command (macOS) or plain-console.sh (Linux)"))
    say("What you can and cannot use is in docs/ACCESS_REPORT.md.")
    say("The guide is docs/PIPELINE_GUIDE.md.")
    # A zip is a perfectly good way to have this kit, and nothing here needs git to run. What a zip
    # cannot do is `git pull`, so the one thing it costs is said here rather than left to be found.
    if "(zip)" in version() or "no stamp" in version():
        say()
        say("This copy came without git (a zip, which is fine: nothing here needs git to run).")
        say("To get a later version you download the zip again and copy cluster_profile.json,")
        say("projects/, outputs/ and uploads/ across from this folder. START_HERE.md, under")
        say("Updating, lists exactly those four and says why ui/.venv is not one of them.")


def version():
    """Which copy of the kit this is, so "are you running the fixed one?" is answered by the output
    and not by memory. A clone has git. A zip has no git at all, and that is what KIT_VERSION is
    for: `git archive` substitutes the commit into it, so the zip carries its own stamp.
    """
    try:
        r = subprocess.run(["git", "-C", str(ROOT), "log", "-1", "--format=%h %cs"],
                           capture_output=True, text=True, timeout=15)
        if (r.stdout or "").strip():
            return "%s (clone)" % r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    stamp = ROOT / "KIT_VERSION"
    if stamp.is_file():
        first = stamp.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
        # Still literal means nobody substituted it: a clone without git on PATH, or a folder
        # copied by hand. Saying which is better than printing $Format:%H$ at someone.
        if first and not first.startswith("$Format"):
            return "%s (zip)" % first[:18]
        return "no stamp: a clone with no git on PATH, or a hand-copied folder"
    return "unknown: no git and no KIT_VERSION in this folder"


if __name__ == "__main__":
    record("")
    record("=" * 72)
    record("setup.py  %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    record("kit       %s  (%s)" % (version(), ROOT))
    record("python    %s  %s" % (sys.version.split()[0], sys.executable))
    record("machine   %s  %s" % (platform.node(), platform.platform()))
    record("=" * 72)
    try:
        main()
    except KeyboardInterrupt:
        say()
        say("Interrupted. Nothing was left half-done; run `python setup.py` again when you want.")
        sys.exit(130)
    except SystemExit:
        raise
    except BaseException:
        # The window may close on its own before anyone can read a traceback, so it goes in the file
        # first and is then printed. Without this, the one run that crashed is the one with no record.
        import traceback
        record(traceback.format_exc())
        say()
        say("This setup hit a fault of its own, which is a bug in the kit and not something you")
        say("did. The whole run, the fault included, is in %s" % LOG)
        say("Send that file to whoever maintains the kit. Nothing was left half-done on the cluster.")
        say()
        traceback.print_exc()
        sys.exit(1)

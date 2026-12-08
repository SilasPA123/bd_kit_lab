# Running the console on the cluster (`--onsite`)

## The honest summary first

**This does not make installation disappear. It moves it.** The kit and its venv still have to exist
somewhere, and `--onsite` moves them from each person's laptop to the cluster, where Python already
exists and where the install is done once for everybody instead of once per machine. A colleague then
needs only two things they already have: an `ssh` command (built into Windows 10 and later, and into
macOS) and a browser. The copy on the cluster is per person, not per lab, for the reason in
"One copy per person" below.

What that buys, measured against the three real failures of 2026-12-08: no Python version to find, no
venv to build, no `pip install`, no Gatekeeper prompt, no `.bat` that closes before you can read it,
and no `known_hosts` to learn. What it does NOT remove is ssh itself, so the key still has to be
registered at the Duke portal once per person. That step needs a NetID password and a Duo approval,
so no installer of any kind can do it.

## Why there is no pure-browser version

A web page cannot open a raw TCP connection, so it cannot speak ssh. There is no arrangement in which
a browser on a laptop talks to Slurm directly. Anything that looks like it does has a server on the
other side doing the ssh, and that server has to run somewhere. `--onsite` is that, with the somewhere
being the cluster itself, which is the one place where no ssh is needed at all.

## What `--onsite` changes, and what it deliberately does not

It swaps exactly three objects, which is the whole surface by which the ENGINE touches the cluster
(measured 2026-12-08: inside `plain/`, every `core.ssh`, `core.scp_up` and `core.scp_down` call
outside `core.py` is in `SshTransport.run`, `SshWriter`'s five methods, and `SshFetcher.get`). Every
route of the console reads through the transport it was handed, so swapping that covers all of them.

**`launch.py` is not covered.** It calls `core.ssh` and `core.scp_up` directly in 9 places, so the
command line still goes over ssh even when it is run on the cluster, ssh'ing to the login node it is
already sitting on. That works, given a key, and is wasteful rather than broken. If the point of
onsite mode for you is to avoid needing a key at all, use the console and not `launch.py`.

| | over ssh | onsite |
|---|---|---|
| reads | `SshTransport` | `onsite.LocalTransport` (`bash -c`) |
| writes | `SshWriter` | `onsite.LocalWriter` (`sbatch` in the run dir) |
| downloads | `SshFetcher` (scp) | `onsite.LocalFetcher` (a copy, and a no-op onto itself) |

Not changed, on purpose:

- **The read-only wrapper still wraps it.** `ReadOnlyTransport` does not care what it is wrapping, so
  onsite mode does not get a weaker read path. A `>` or an `rm` in a read command still raises.
- **The server still binds `127.0.0.1` and still demands the per-session token.** Reaching the port is
  a separate decision from running the code here, with its own exposure, and it is not implied by this.
- **Dry run first still applies.** The plan, the `plan_token` and the sha256 comparison are untouched.
- **`/api/me` reports `onsite: true`,** so the page can say which machine it is answering about. Being
  a flag rather than a guess from the transport's type is deliberate, the same as `demo`.

It **refuses to start where there is no Slurm** (`squeue` or `sinfo` on `PATH`). That guard is the one
new hazard this mode introduces: with ssh, a wrong profile fails to connect and says so, while a local
transport on a laptop would answer every read about the laptop and label it the cluster. A confident
wrong answer is worse than a refusal.

## Route A: an ssh tunnel. This works today

### One copy per person, and the reason it is not one copy for the lab

`cluster_profile.json` holds `ssh.user` and `runs.base_dir`, and the console reads both: `sacct -u
<user>` for the run list, and that base directory for everything it writes. So one installation
serving two people would show the first person's jobs to the second and submit into the first
person's run directory. The laptop console has always been one person per machine (it says so in
`ui/server.py`'s own docstring), and onsite mode does not change that: it is one copy per NetID,
in that person's own space.

That is still a real improvement on the laptop route. The copy is three commands, it happens on a
machine that already has Python, and it never has to be repeated when they get a new laptop or a
Mac.

### The setup, once per person

The repo is **private**, so a `git clone` on the cluster would stop at a credential prompt. Copy it
up from a machine that already has it instead, which needs no new credential:

```bash
# on the laptop that already has the kit (this is how scripts/ already travels, one level up)
scp -r /c/Users/<you>/Desktop/Pipelines/bd_kit_lab <netid>@dcc-login.oit.duke.edu:/hpc/group/dhvi/AzoiteiLab/<netid>/
```

Then on the cluster. The venv build is minutes of `pip`, so it is a compute-node job and not a
login-node command:

```bash
srun -p common -c 2 --mem 4G -t 30 --pty bash               # a compute node for the install
cd /hpc/group/dhvi/AzoiteiLab/<netid>/bd_kit_lab
python3 -m venv ui/.venv && ui/.venv/bin/pip install -r ui/requirements.txt
python setup.py                 # the usual wizard, for this person's own cluster_profile.json
exit
```

`setup.py` still asks about ssh, and in onsite mode none of the console's own calls need it. Leaving
that part working is worth it anyway: `launch.py` from a laptop, and the key the portal step
registers, are the same key either way.

Then, each session, start it on the cluster and leave it running:

```bash
cd /hpc/group/dhvi/AzoiteiLab/<netid>/bd_kit_lab
ui/.venv/bin/python ui/server.py --onsite --no-browser --port 8765
```

and from the laptop, in its own terminal:

```bash
ssh -L 8765:localhost:8765 <netid>@dcc-login.oit.duke.edu
```

The console prints a link with a one-time token in it. **Open that exact link**, not a bare
`http://127.0.0.1:8765/`, which answers 401 on purpose (see "Why the link has a token" below). The
first visit exchanges the token for a cookie and the address bar is clean after it.

Nothing about the loopback guard needs relaxing: the browser connects to the laptop's own loopback,
the tunnel exits on the cluster's loopback, and the `Host` header is a loopback name at both ends.

### Why the link has a token, and why loopback is not a boundary here

This is the one place where moving the server onto the cluster genuinely changes the security
picture, and it was missed in the first version of this work.

On a laptop, `127.0.0.1` is effectively one person, so a page that embedded the session token and
served it to any request was an accepted exposure. **A login node is a multi-user machine.** Every
other person logged into `dcc-login` can reach `127.0.0.1:8765`, and the port is trivially found
with `ss -tlnp`. If that page handed out the token, they could call `POST /api/runs` and submit jobs
under YOUR NetID, into YOUR run directory, against YOUR allocation, and the audit log would record
it as yours.

So `GET /` now requires a **session id** (in the link once, then in an `HttpOnly`,
`SameSite=Strict` cookie) in every mode, not only onsite, so there is no security property that
depends on a flag. The **API token is a second, different secret** and lives only in the page's own
markup: it is in no URL, no cookie, no shell history, no `argv` and no redirected log. That split
matters for a reason worth knowing, below.

### A TCP port on a shared machine cannot be made private, and the first version of this said it could

The paragraph here used to end "the threat here is an ordinary other user on the same login node,
and that one is now closed". **That was too strong**, and a second review round was right to say so.
Two facts make it too strong, and neither is fixable with a better secret:

- **Cookies are not isolated by port, and a URL's port is not part of its "site".** A cookie set by
  `127.0.0.1:8765` is sent to `127.0.0.1:9999`, and `SameSite=Strict` does not stop a top-level
  navigation there, because both are the same site. So another user on the node can listen on their
  own loopback port, and one visit to it in the same browser hands them every cookie this host has
  set. With the API token AS the cookie value, that was API access outright; it is now a session id,
  which is one step less and still a bearer secret.
- **A secret in a URL is a secret in a child process's `argv`**, which `/proc` makes readable to
  other users on most Linux hosts. Onsite mode therefore **never launches a browser**, which also
  happens to be plain sense: a login node has no desktop browser. It prints the link instead.

So the residual risk of **onsite over a TCP port** is honest to state: every other user on that node
can reach the port, and the session link and cookie are then the only thing between them and this
console. They cannot read the page without one, and they cannot call the API without the token that
only the page carries. But a port on a multi-user machine is not a boundary, and no amount of token
design makes it one.

### A Unix socket, which is what `--onsite` now uses by default

    ui/.venv/bin/python ui/server.py --onsite --no-browser

No port at all. The socket goes in a per-user directory at mode `0700` under `$XDG_RUNTIME_DIR` or
`/tmp`, so **other users are refused by the kernel instead of by a secret**, and a secret that
cannot leak is the only kind worth relying on. `/tmp` and not your home directory on purpose: a home
on a networked filesystem (`/hpc/home` is one) cannot always host a Unix socket, and a socket only
ever needs to be reachable from the node that is serving it. A directory somebody else can write to
is refused rather than quietly `chmod`'ed.

Reach it the same way, with the socket path in place of the port:

```bash
ssh -L 8765:/tmp/plain-console-<uid>/console.sock <netid>@dcc-login.oit.duke.edu
```

(OpenSSH has forwarded a local port to a remote Unix socket since 6.7; the Windows 10 and macOS
built-in clients are both far newer.) The console prints the exact command when it starts.

**It is the default for `--onsite`, and it was not for one commit.** The reason given then was
that `asyncio` has no `create_unix_server` on Windows, so the bind could not be verified on the
machine this was written on. That reason never applied to this mode: **onsite refuses to start
without Slurm, so it never runs on Windows at all.** A port on a shared node is reachable by every
user of that node, so the safe thing has to be what you get without asking for it.

`--onsite-tcp` opts out, for the OnDemand route or anywhere a port genuinely has to be proxied, and
it prints what that exposes instead of being quiet about it.

**What is still unverified, and is said rather than hidden:** the bind itself has not run yet,
because it cannot run on Windows. If it fails on the cluster you get an error from uvicorn and
`--onsite-tcp` gets you going in the meantime; that is a loud, recoverable failure with the way out
named, which is the difference between this and the VPN advice. Every DECISION around it (the path,
the ownership, the symlink, the mode) is unit-tested.

### What the socket directory is checked for, and why the mode alone was not enough

The first version made the directory, `chmod`'ed it to `0700`, **swallowed a failed chmod**, and
then checked only the mode. That is a hole, and it is worth writing down because it looks safe:

`/tmp` is world-writable and a uid is public (`id <netid>` tells anyone). So another user can create
`/tmp/plain-console-<your uid>` **first**, owned by them, at mode `0700`. The `chmod` then fails
because you are not the owner, the failure was ignored, the mode check saw `0700` and approved, and
the socket was bound inside a directory that user controls. They unlink it, bind their own at the
same path, and the `ssh -L` on your end forwards into their socket: they see the session, the API
token and everything the console does, and can drive it.

So the directory is now refused unless all of it holds: it is not a symbolic link (`mkdir` with
`exist_ok=True` succeeds on a symlink to a directory, and then every other check is describing
somebody else's directory), it is owned by you, and nobody else can enter it. It is `lstat`ed and
not `stat`ed, for the same reason. **A `chmod` that fails is itself a refusal**, since the usual
cause is that somebody else owns the directory. Nothing is repaired: a directory this process did
not create is not its to fix.

What is out of scope for all of this, stated plainly: anyone who can read your home directory or
`/proc` as you, and anyone who is root, was never defended against here and is not now.

### One thing to decide, not to assume

That leaves a long-lived Python process on a **shared login node**. The commands it runs are the same
light ones (`squeue`, `sacct`, `ls`, `stat`, `df`, `sbatch`) that the ssh transport already sends from
a laptop, so the work is identical and rule 2 is not being bent. What is new is the idling uvicorn
process itself. It is small, but "small and long-lived on a login node" is OIT's call and not mine.

The alternative that avoids the question entirely is to run it inside an interactive job and tunnel
two hops:

```bash
# on the login node
srun -p common -c 2 --mem 4G -t 480 --pty bash      # note which node you land on
cd /hpc/.../bd_kit_lab && ui/.venv/bin/python ui/server.py --onsite --no-browser --port 8765

# on the laptop, in its own terminal, with <node> being the compute node's name
ssh -J <netid>@dcc-login.oit.duke.edu -L 8765:localhost:8765 <netid>@<node>
```

The cost is that the console dies with the job's walltime, and the GPU partition is not where an idle
web server belongs, so use `common`.

## Route B: Open OnDemand. Needs one answer from OIT first

Duke runs Open OnDemand at `dcc-ondemand-01.oit.duke.edu`: NetID login, a shell, a file manager, job
submission and interactive apps, all in the browser with no local ssh client at all. That would be the
genuinely zero-install route.

**What is not verified, and must not be written as though it were:** OnDemand proxies a port only for
an app that has an app definition installed, and whether a user can add their own under
`~/ondemand/dev/` depends on whether the administrator enabled app development. Nobody here has
checked that for Duke. Until somebody asks OIT, Route A is the one that works.

If app development is enabled, the app is small: OnDemand's generic interactive-app template runs a
command on a compute node and proxies one port, which is exactly the shape of
`ui/server.py --onsite --no-browser --port $port`. The loopback bind would have to change for that,
since OnDemand's proxy reaches the job over the network rather than over loopback, and that change is
the one that genuinely weakens a guard. It should be its own decision, with its own reading of what
OnDemand's own authentication is doing in front of it, and not folded into this.

## The laptop still works the same way

Nothing here removes the normal route. Without `--onsite` the console speaks ssh from the laptop
exactly as before, and `--demo` still needs no cluster at all. The three modes are mutually
intelligible, and `--onsite --demo` is refused in words, because one runs the real commands here and
the other runs none at all.

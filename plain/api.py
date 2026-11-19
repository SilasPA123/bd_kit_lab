"""Read-only API for the plain toolbox (step 1 of docs/UI_PLAN.md). Stdlib only.

Every function takes the profile dict and a Transport and returns JSON-ready dicts and lists.
Nothing here submits, cancels, uploads or writes. Cluster calls are batched: one call per refresh,
never one per run. A web server (later) is a thin wrapper over these functions.
"""
import os
import re
import shlex

from . import advice
from .adapters import ADAPTERS, LOCAL_BIN_EXE
from .registry import REGISTRY

RUN_ID_RE = re.compile(r"^\d{8}_\d{6}_[A-Za-z0-9][A-Za-z0-9._-]*$")   # core.new_run_id: <ts>_<tool>[_<label>]

# Profile keys that must be EXECUTED by the user. Everything else only has to be readable.
# (source_bin* are deliberately "read": the toolbox copies them to plain_bin/ because the originals
# are not executable.)
_INTERP_KEYS = ("venv_path", "env_path", "conda_env")
_EXEC_KEYS = ("container_path", "hbplus_path", "exe")
_USER_WRITE_KEYS = (("runs", "base_dir"), ("runs", "scratch_dir"), ("runs", "local_bin_dir"),
                    ("ssh", "remote_repo_dir"))


class ApiError(Exception):
    def __init__(self, code, message, hint=""):
        Exception.__init__(self, message)
        self.code, self.message, self.hint = code, message, hint

    def to_dict(self):
        return {"code": self.code, "message": self.message, "hint": self.hint}


# ------------------------------------------------------------------ tools
def _is_wired(name):
    """An adapter exists in this checkout, or the tool is a driver (e.g. optimize_mpnn: a multi-round loop that
    submits other tools' jobs, so it has no sbatch adapter of its own)."""
    r = REGISTRY[name]
    return bool(r.get("wired")) and (name in ADAPTERS or bool(r.get("driver")))


def tool_catalog():
    """Every registered tool with its status. `wired` means an adapter exists in this checkout."""
    out = []
    for name in sorted(REGISTRY):
        r = REGISTRY[name]
        out.append({
            "name": name, "category": r.get("category"), "summary": r.get("summary"),
            "wired": _is_wired(name), "driver": bool(r.get("driver")), "gpu": bool(r.get("gpu", True)),
            "needs": list(r.get("needs", [])), "needs_any": list(r.get("needs_any", [])),
            "best_for": list(r.get("best_for", [])), "params": dict(r.get("params") or {}),
            "outputs": r.get("outputs"), "notes": r.get("notes"), "blocked": r.get("blocked"),
        })
    return out


# ------------------------------------------------------------------ health (per-user access)
def profile_paths(prof):
    """(tool, key, kind, path) for every absolute path in the profile. kind: interp|exec|write|read."""
    items = []
    for tool, block in sorted(prof.get("tools", {}).items()):
        for key, val in sorted(block.items()):
            if key.startswith("_") or not isinstance(val, str) or not val.startswith("/"):
                continue
            kind = "interp" if key in _INTERP_KEYS else "exec" if key in _EXEC_KEYS else "read"
            items.append((tool, key, kind, val))
    for section, key in _USER_WRITE_KEYS:
        val = prof.get(section, {}).get(key)
        if isinstance(val, str) and val.startswith("/"):
            items.append(("_user", key, "write", val))
    # The CPU utilities run from the user's OWN copy under local_bin_dir, which `setup-bin` makes. The
    # shared original being readable says nothing about whether the tool works, so check the copy.
    bins = (prof.get("runs") or {}).get("local_bin_dir")
    if isinstance(bins, str) and bins.startswith("/"):
        for tool, exe in sorted(LOCAL_BIN_EXE.items()):
            if tool in prof.get("tools", {}):
                items.append((tool, "local_copy", "exec", "%s/%s" % (bins.rstrip("/"), exe)))
    return items


def unset_keys(prof):
    """(tool, key) for every path the kit deliberately does not ship, left as an empty string.

    An empty value is not a typo and not an absent key: it marks a path that lives under another
    person's directory, so shipping it would ship their NetID. There is nothing to check on the
    cluster and nothing to guess, so it becomes a problem of its own and the advice says to ask the
    lab for it. Skipping it silently would let the tool report `ok` and fail only at submit time.
    """
    return [(tool, key)
            for tool, block in sorted(prof.get("tools", {}).items())
            for key, val in sorted(block.items())
            if not key.startswith("_") and isinstance(val, str) and not val.strip()]


# `whose` answers the question a failed check leaves behind: whom do I ask? It walks up from the path
# until something can still be seen, and reports that directory and its owner. The first directory you
# cannot enter is exactly where the permission stops, and for a MISSING path the deepest one that does
# exist is where the trail ends. Only called for a path that already failed, so it costs nothing when
# everything is fine, and like the rest of this script it only reads.
_CHK = r'''whose() {
  q="$2"; n=0
  while [ -n "$q" ] && [ "$q" != "/" ] && [ "$n" -lt 16 ]; do
    if u=$(stat -c %U "$q" 2>/dev/null); then echo "WHO|$1|$q|$u"; return; fi
    q="${q%/*}"; n=$((n+1))
  done
  echo "WHO|$1||"
}
chk() {
  k="$1"; p="$2"
  if ! s=$(stat -c %F "$p" 2>&1); then
    case "$s" in *ermission*) echo "NOACCESS|$p";; *) echo "MISSING|$p";; esac; whose "$p" "$p"; return
  fi
  case "$k" in
    interp) t=$(readlink -f "$p/bin/python" 2>/dev/null)
            if [ -n "$t" ] && [ -x "$t" ]; then echo "OK|$p"; else echo "NOEXEC|$p|$t"; whose "$p" "${t:-$p}"; fi;;
    exec)   if [ -x "$p" ]; then echo "OK|$p"; else echo "NOEXEC|$p"; whose "$p" "$p"; fi;;
    write)  if [ -w "$p" ]; then echo "OK|$p"; else echo "NOWRITE|$p"; whose "$p" "$p"; fi;;
    *)      if [ -r "$p" ]; then echo "OK|$p"; else echo "NOREAD|$p"; whose "$p" "$p"; fi;;
  esac
}
'''


def health_script(items):
    """Bash that tests each path AS THE USER WHO RUNS IT. Only stat/readlink/test, nothing writes."""
    lines = [_CHK]
    for _tool, _key, kind, path in items:
        lines.append("chk %s %s" % (kind, shlex.quote(path)))
    return "\n".join(lines) + "\n"


_BLOCKING = ("NOACCESS", "NOEXEC", "NOREAD", "NOWRITE")
_USERNAME = re.compile(r"[^A-Za-z0-9._-]")


_SEVERITY = ("ok", "unwired", "no_profile", "missing", "blocked")      # worst last


def _derive_driver_status(tools):
    """A driver tool is only as usable as what it launches: every `needs` tool must be ok, and at least one of
    `needs_any` (alternatives, e.g. any structure predictor). Problems list the dependency, not a path."""
    for name in sorted(REGISTRY):
        r = REGISTRY[name]
        if not r.get("driver"):
            continue
        probs, status = [], "ok"
        for dep in r.get("needs", []):
            st = tools.get(dep, {}).get("status", "unwired")
            if st != "ok":
                probs.append({"key": "needs", "path": dep, "status": st})
                status = max(status, st, key=_SEVERITY.index)
        alts = r.get("needs_any", [])
        if alts and not any(tools.get(d, {}).get("status") == "ok" for d in alts):
            worst = min((tools.get(d, {}).get("status", "unwired") for d in alts), key=_SEVERITY.index)
            probs += [{"key": "needs_any", "path": d, "status": tools.get(d, {}).get("status", "unwired")} for d in alts]
            status = max(status, worst, key=_SEVERITY.index)
        tools[name] = {"status": status, "problems": probs}


def health(prof, transport):
    """Can the user running this transport actually use each tool? One ssh call, read-only.

    Status per tool: ok | blocked (exists but this user cannot read or execute it) | missing | unwired
    | no_profile. The interpreter check is the one that catches a venv whose Python lives in
    someone's private ~/.local.
    """
    items = profile_paths(prof)
    unset = unset_keys(prof)
    r = transport.run("bash -s", stdin=health_script(items))
    if r.returncode != 0:
        raise ApiError("cluster_unreachable", "health check failed: %s" % (r.stderr or r.stdout).strip()[:200],
                       "check ssh key and network, then run `python launch.py doctor`")
    # Keyed by path, so two tools that name the same directory share its verdict. That holds
    # because the check kind comes from the profile KEY, not from the tool, and a test pins it.
    verdict, owners = {}, {}
    for line in r.stdout.splitlines():
        parts = line.split("|")
        if len(parts) >= 2 and parts[0] in ("OK", "MISSING") + _BLOCKING:
            verdict[parts[1]] = parts[0]
        elif parts[0] == "WHO" and len(parts) >= 4 and parts[3]:
            # On NFS an unmapped uid comes back as a number or as nobody; it is reported as given and
            # only sanitised, because a username is about to be shown to someone as "ask this person".
            owners[parts[1]] = {"dir": parts[2], "user": _USERNAME.sub("", parts[3])[:32]}
    tools = {}
    for name in sorted(REGISTRY):
        wired = _is_wired(name)
        if REGISTRY[name].get("driver"):
            continue                                  # derived from its dependencies below
        probs = [{"key": k, "path": p, "status": verdict.get(p, "UNCHECKED")}
                 for t, k, _kind, p in items if t == name and verdict.get(p) != "OK"]
        probs += [{"key": k, "path": "", "status": "UNSET"} for t, k in unset if t == name]
        if not wired:
            status = "unwired"
        elif name not in prof.get("tools", {}):
            status = "no_profile"
        elif any(x["status"] in _BLOCKING for x in probs):
            status = "blocked"
        elif probs:
            status = "missing"
        else:
            status = "ok"
        tools[name] = {"status": status, "problems": probs}
    _derive_driver_status(tools)
    # The diagnosis above says WHAT is wrong. advice says what to do about it, which is the only part
    # a lab member can act on, and it needs the owners (from the cluster) and ACCESS (from the
    # registry) together. Attached here so every consumer, page and CLI and preflight, gets the same
    # sentence instead of writing its own.
    ok_tools = {n for n, t in tools.items() if t["status"] == "ok"}
    for name, t in tools.items():
        t["advice"] = advice.for_tool(name, t["status"], t["problems"], owners, prof["ssh"]["user"], ok_tools)
    user =[{"key": k, "path": p, "status": verdict.get(p, "UNCHECKED")} for t, k, _kind, p in items if t == "_user"]
    return {"user": prof["ssh"]["user"], "tools": tools, "user_paths": user,
            "user_paths_ok": all(x["status"] == "OK" for x in user)}


# ------------------------------------------------------------------ runs
def _state(raw):
    return (raw.split() or ["UNKNOWN"])[0]


def list_runs(prof, transport, days=7, limit=200):
    """Every job of this user in the last `days`, most recently submitted first.

    One sacct call. `kind` tells what a row is, because the page must show what is really on the cluster:
      run          WorkDir is plain_runs/<run_id>: submitted by this toolbox; has a log and a script to show
      maintenance  a plain_* job whose WorkDir is elsewhere (install jobs from maintenance/*.sbatch)
      external     anything else (e.g. a pipeline_bdark campaign): listed so the queue is not misleading,
                   but there is no toolbox log to tail, so its id is job_<JobID>, not a run id
    """
    days = max(1, min(int(days), 90))
    user = prof["ssh"]["user"]
    base = prof["runs"]["base_dir"].rstrip("/") + "/"
    cmd = "sacct -u %s -S now-%ddays -X -n -P --format=JobID,JobName,State,Elapsed,Start,End,Partition,WorkDir,Submit" % (
        shlex.quote(user), days)
    r = transport.run(cmd)
    if r.returncode != 0:
        raise ApiError("sacct_failed", "sacct failed: %s" % (r.stderr or r.stdout).strip()[:200],
                       "accounting may be unavailable from this node")
    runs = []
    for line in r.stdout.splitlines():
        f = line.split("|")
        if len(f) < 9:
            continue
        # A JobName may itself contain '|', which would shift every later field and misreport the
        # state. JobID is first, the last 7 fields are State..Submit, everything between is the name.
        # (A WorkDir containing '|' is still ambiguous and would be absorbed into the name.)
        f = [f[0], "|".join(f[1:-7])] + f[-7:]
        name = f[1]
        if f[7].startswith(base):
            kind, run_id = "run", os.path.basename(f[7].rstrip("/"))
        else:
            kind, run_id = ("maintenance" if name.startswith("plain_") else "external"), "job_" + f[0]
        tool = name[len("plain_"):] if name.startswith("plain_") else name
        runs.append({"run_id": run_id, "job_id": f[0], "tool": tool, "kind": kind, "name": name, "state": _state(f[2]),
                     "elapsed": f[3], "start": f[4], "end": f[5], "partition": f[6], "run_dir": f[7], "submitted": f[8]})
    # Submit time is the stable "most recent first" key: it exists for jobs cancelled before they started.
    runs.sort(key=lambda x: x["submitted"], reverse=True)
    return runs[:max(1, int(limit))]


def queue_overview(prof, transport, partition=None):
    """Who holds the partition right now. The dhvi-gpu partition is small and shared by the whole DHVI."""
    part = partition or prof["slurm"]["partition"]
    r = transport.run("squeue -p %s -h -o %s" % (shlex.quote(part), shlex.quote("%u|%T")))
    if r.returncode != 0:
        raise ApiError("squeue_failed", "squeue failed: %s" % (r.stderr or r.stdout).strip()[:200])
    by_user, running, pending = {}, 0, 0
    for line in r.stdout.splitlines():
        if "|" not in line:
            continue
        u, st = line.split("|", 1)
        by_user.setdefault(u, {}).setdefault(st, 0)
        by_user[u][st] += 1
        running += st == "RUNNING"
        pending += st == "PENDING"
    return {"partition": part, "running": running, "pending": pending, "by_user": by_user}


def _run_dir(prof, run_id):
    if not RUN_ID_RE.match(run_id or ""):
        raise ApiError("bad_run_id", "not a valid run id: %r" % (run_id,), "expected <YYYYMMDD>_<HHMMSS>_<tool>[_<label>]")
    return prof["runs"]["base_dir"].rstrip("/") + "/" + run_id


def tail_log(prof, transport, run_id, lines=60):
    """Last `lines` of the newest slurm_*.log of a run."""
    d = _run_dir(prof, run_id)
    n = max(1, min(int(lines), 500))
    script = ('f=$(ls -t %s/slurm_*.log 2>/dev/null | head -1)\n'
              'if [ -n "$f" ]; then tail -n %d "$f"; else echo "NO_LOG"; fi\n') % (shlex.quote(d), n)
    r = transport.run("bash -s", stdin=script)
    if r.returncode != 0:
        # Without this a failed ssh looks like "found, but empty", which reads as an empty log file.
        raise ApiError("cluster_unreachable", "could not read the log: %s" % (r.stderr or r.stdout).strip()[:200],
                       "check ssh key and network, then run `python launch.py doctor`")
    text = r.stdout
    found = not text.startswith("NO_LOG")
    return {"run_id": run_id, "found": found, "log": text if found else ""}


def run_script(prof, transport, run_id):
    """The sbatch script that was actually sent for a run (job.sbatch), for the 'what did I submit' view."""
    d = _run_dir(prof, run_id)
    r = transport.run("bash -s", stdin='cat %s/job.sbatch 2>/dev/null || echo "NO_SCRIPT"\n' % shlex.quote(d))
    if r.returncode != 0:
        raise ApiError("cluster_unreachable", "could not read job.sbatch: %s" % (r.stderr or r.stdout).strip()[:200],
                       "check ssh key and network, then run `python launch.py doctor`")
    ok = not r.stdout.startswith("NO_SCRIPT")
    return {"run_id": run_id, "found": ok, "script": r.stdout if ok else ""}

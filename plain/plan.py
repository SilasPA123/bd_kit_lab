"""Plan a run: everything the user should see BEFORE a job is sent. Stdlib only.

Step 3 of docs/GUI_SPEC.md. `plan()` renders the exact script and answers the questions that need the
cluster, and it writes nothing: no directory, no upload, no sbatch. Every cluster fact it needs comes
from ONE `bash -s` round trip (`checks_script`), which only runs `stat`, `ls`, `df`, `squeue` and
`sinfo`, so it is safe through `ReadOnlyTransport`.

The result carries a `plan_token`, the sha256 of the rendered script. Submit (step 4) re-renders and
compares, so a run can only be sent as it was reviewed: change any field and the hash moves.

Each precondition is a dict with a `status`:
    pass     checked, fine
    warn     checked, allowed, but the user should know (and `confirm_required` may be set)
    fail     do not submit
    unknown  could not be checked (no history, cluster said nothing); never silently a pass
"""
import hashlib
import json
import os
import shlex

from . import advice, api, core
from .adapters import ADAPTERS
from .registry import REGISTRY, USES_SCRIPT

# Above these the review screen asks for a deliberate confirmation (docs/GUI_SPEC.md, "The write path").
MAX_QUIET_GPU_JOBS = 1          # own running or pending GPU jobs
MAX_QUIET_GPU_HOURS = 12.0      # requested walltime x GPUs, not observed usage
LOW_SPACE_GB = 20.0             # warn below this
NO_SPACE_GB = 1.0               # fail below this


def hours(spec):
    """Slurm duration to float hours. Returns None when it cannot be read rather than guessing.

    Slurm's own grammar, which is not self-evident: a bare integer is MINUTES, two parts are MM:SS,
    three are HH:MM:SS, and `D-` prefixes days. sacct's Elapsed uses the same spelling, so one parser
    serves both the requested limit and the observed runtime.
    """
    s = str(spec or "").strip()
    if not s or s.upper() in ("UNLIMITED", "INVALID", "PARTITION_LIMIT", "NOT_SET"):
        return None
    days = 0.0
    if "-" in s:
        head, _, s = s.partition("-")
        if not head.isdigit():
            return None
        days = float(head)
    parts = s.split(":") if s else ["0"]
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    if len(parts) == 1:
        h = nums[0] / 60.0 if not days else nums[0]        # bare int: minutes, unless days came first
    elif len(parts) == 2:
        h = nums[0] / 60.0 + nums[1] / 3600.0
    elif len(parts) == 3:
        h = nums[0] + nums[1] / 60.0 + nums[2] / 3600.0
    else:
        return None
    return days * 24.0 + h


def gpu_request(slurm):
    """(gpu_type, count) from a `gres` like `gpu:a6000:1`. Count-only (`gpu:2`) has no type."""
    gres = str((slurm or {}).get("gres") or "")
    if not gres:
        return None, 0
    parts = gres.split(":")
    if len(parts) >= 3:
        return parts[1], int(parts[2]) if parts[2].isdigit() else 1
    if len(parts) == 2:
        return (None, int(parts[1])) if parts[1].isdigit() else (parts[1], 1)
    return None, 0


def slurm_block(tool, prof, overrides=None):
    """The Slurm settings a run would get, resolved the same way render_sbatch resolves them.

    Kept here as well so the review screen can show the block without parsing the script back, and
    `_force_cpu` is read without popping it: render_sbatch is the one that consumes it.
    """
    ov = dict(overrides or {})
    wants_gpu = REGISTRY.get(tool, {}).get("gpu", True)
    if ov.pop("_force_cpu", False):
        wants_gpu = False
    sl = dict(prof["slurm"] if wants_gpu else prof.get("cpu_slurm", prof["slurm"]))
    if not wants_gpu:
        sl.pop("gres", None)
    sl.update(ov)
    sl["gpu"] = bool(wants_gpu and sl.get("gres"))
    return sl


# ------------------------------------------------------------------ the one cluster call
def _paths_to_check(tool, params, prof, run_dir):
    """(kind, path) for every remote path a plan needs to look at. kind: input|dir|rundir|space."""
    out = [("rundir", run_dir), ("space", prof["runs"]["base_dir"])]
    seen = set(p for _k, p in out)
    fp = getattr(ADAPTERS.get(tool), "FILE_PARAMS", []) if tool in ADAPTERS else []
    for k in fp:
        v = params.get(k)
        # Only absolute remote paths are checked on the cluster. A local path is checked on this
        # machine (it is about to be uploaded), and a relative one is the user's own cwd, not ours.
        if v and v.startswith("/") and not os.path.exists(v) and v not in seen:
            out.append(("input", v))
            seen.add(v)
    for k in ("out", "out_dir", "design_path", "workdir", "dir", "data"):
        v = params.get(k)
        if v and v.startswith("/") and not os.path.exists(v) and v not in seen:
            out.append(("dir", v))
            seen.add(v)
    # A stage that runs one of OUR scripts needs that script to be on the cluster, which is what
    # `launch.py push` does. Checking it here turns "you have not pushed since you cloned this" from
    # a job that dies in its first second into a precondition with a name, before anything is queued.
    script = USES_SCRIPT.get(tool)
    if script:
        path = "%s/scripts/%s" % (prof["ssh"]["remote_repo_dir"].rstrip("/"), script)
        if path not in seen:
            out.append(("input", path))
            seen.add(path)
    return out


def checks_script(paths, user, partition):
    """One read-only bash script for every cluster fact a plan needs.

    Tagged lines, never fixed-width columns: `sinfo -O` with narrow fields silently runs the node name
    into the next field, and a bad `squeue -O` field name is dropped with exit code 0. Both were seen
    on this cluster, so this asks with `%` codes and splits on an explicit delimiter.
    """
    lines = ['p_info() { p="$1"',
             '  if [ -d "$p" ]; then n=$(ls -A "$p" 2>/dev/null | wc -l); echo "P|$p|dir|$n"',
             '  elif [ -e "$p" ]; then s=$(stat -c %s "$p" 2>/dev/null); echo "P|$p|file|$s"',
             '  else echo "P|$p|missing|0"; fi; }']
    for kind, path in paths:
        q = shlex.quote(path)
        if kind == "space":
            lines.append('df -Pk %s 2>/dev/null | awk \'NR==2{print "SPACE|"$4"|"$6}\'' % q)
        else:
            lines.append("p_info %s" % q)
    lines.append('squeue -h -u %s -o "MINE|%%i|%%T|%%b|%%l|%%P" 2>/dev/null || true' % shlex.quote(user))
    lines.append('sinfo -h -p %s -O "Gres:60,GresUsed:60,StateLong:24" 2>/dev/null '
                 '| awk \'{print "NODE|"$1"|"$2"|"$3}\' || true' % shlex.quote(partition))
    return "\n".join(lines) + "\n"


def parse_checks(text):
    """Tagged lines from checks_script into {paths, space, mine, nodes}."""
    paths, space, mine, nodes = {}, None, [], []
    for line in (text or "").splitlines():
        f = line.split("|")
        if f[0] == "P" and len(f) >= 4:
            paths[f[1]] = {"kind": f[2], "size": int(f[3]) if f[3].isdigit() else 0}
        elif f[0] == "SPACE" and len(f) >= 3:
            space = {"avail_gb": round(int(f[1]) / 1048576.0, 1) if f[1].isdigit() else None, "mount": f[2]}
        elif f[0] == "MINE" and len(f) >= 6:
            mine.append({"job_id": f[1], "state": f[2], "gres": f[3], "time_limit": f[4], "partition": f[5]})
        elif f[0] == "NODE" and len(f) >= 4:
            nodes.append({"gres": f[1], "used": f[2], "state": f[3]})
    return {"paths": paths, "space": space, "mine": mine, "nodes": nodes}


# ------------------------------------------------------------------ GPU capacity
def _gres_items(spec):
    """[(type, count)] from a gres string. Handles every spelling this cluster produces:

        gpu:a6000:4(S:0-1)      sinfo Gres
        gpu:a6000:0(IDX:N/A)    sinfo GresUsed, nothing in use
        gres/gpu:a6000:1        squeue %b, a job's request
        gpu:2                   a count with no type
        (null)                  a node with no gres at all
    """
    out = []
    for chunk in str(spec or "").split(","):
        body = chunk.strip().split("(")[0]
        if body.startswith("gres/"):
            body = body[len("gres/"):]
        parts = body.split(":")
        if len(parts) < 2 or parts[0] != "gpu":
            continue
        if len(parts) == 2:
            out.append((None, int(parts[1]) if parts[1].isdigit() else 1))
        else:
            out.append((parts[1], int(parts[2]) if parts[2].isdigit() else 1))
    return out


def _gres_count(spec, gpu_type=None):
    """GPUs in a gres string; with `gpu_type`, only those of that type."""
    return sum(n for t, n in _gres_items(spec) if gpu_type is None or t == gpu_type)


def gpu_capacity(nodes, gpu_type):
    """Idle GPUs per type in the partition, from sinfo's Gres and GresUsed.

    A node that is down or drained has no usable GPUs however its Gres reads, which is the difference
    between "the partition owns four a6000" and "you can have one now".
    """
    by_type = {}
    for n in nodes:
        live = not any(w in n["state"].lower() for w in ("down", "drain", "fail", "unknown", "maint"))
        for t, have in _gres_items(n["gres"]):
            slot = by_type.setdefault(t, {"total": 0, "idle": 0})
            slot["total"] += have
            slot["idle"] += max(0, have - _gres_count(n["used"], t)) if live else 0
    mine = by_type.get(gpu_type) if gpu_type else None
    return {"type": gpu_type, "total": mine["total"] if mine else 0,
            "idle": (mine["idle"] if mine else 0) if gpu_type else None, "by_type": by_type}


# ------------------------------------------------------------------ history (no extra cluster call)
def history(runs, tool):
    """Observed runtime of this user's past finished runs of the same tool, from an existing sacct list.

    The honest basis for an estimate: a hardcoded table would be a guess presented as a number. When
    there is no history the estimate is `unknown`, not a default.
    """
    done = [r for r in (runs or []) if r.get("tool") == tool and r.get("state") == "COMPLETED"]
    vals = sorted(h for h in (hours(r.get("elapsed")) for r in done) if h)
    if not vals:
        return {"n": 0, "median_hours": None, "max_hours": None}
    mid = len(vals) // 2
    med = vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2.0
    return {"n": len(vals), "median_hours": round(med, 2), "max_hours": round(vals[-1], 2)}


# ------------------------------------------------------------------ the plan
def _check(cid, label, status, message, hint="", confirm=False):
    return {"id": cid, "label": label, "status": status, "message": message, "hint": hint,
            "confirm": bool(confirm)}


def plan(tool, params, prof, transport, overrides=None, label=None, health=None, runs=None,
         run_id=None, pending=None, prelude=None):
    """Render the script and check the preconditions. Writes nothing, anywhere.

    `health` and `runs` are passed in when the caller already has them (the server caches both), so a
    plan costs exactly one ssh round trip. Raises SystemExit for an adapter refusal, as the CLI does,
    and api.ApiError when the cluster cannot be reached.

    The last three are for a chained stage (`plain/chain.py`): `run_id` because that stage's own
    directory is written into its conversion command and so has to be decided before the script is
    rendered, `prelude` for the conversion itself, and `pending` for the paths an earlier stage of
    the same chain creates. Without `pending` every chained stage would report its input as missing,
    which is true at this moment and useless as a warning.
    """
    overrides = dict(overrides or {})
    pending = dict(pending or {})
    run_id = run_id or core.new_run_id(tool, label)
    run_dir = "%s/%s" % (prof["runs"]["base_dir"].rstrip("/"), run_id)
    sl = slurm_block(tool, prof, overrides)
    # render_sbatch pops _force_cpu, so slurm_block above must be computed from a copy, not after.
    remote = core.prepare_files(tool, params, prof, run_dir, upload=False)
    script = core.render_sbatch(tool, remote, prof, run_dir, dict(overrides), prelude=prelude)

    paths = _paths_to_check(tool, params, prof, run_dir)
    r = transport.run("bash -s", stdin=checks_script(paths, prof["ssh"]["user"], sl["partition"]))
    if r.returncode != 0:
        raise api.ApiError("cluster_unreachable", "the preflight checks could not run: %s"
                           % (r.stderr or r.stdout).strip()[:200],
                           "check ssh key and network, then run `python launch.py doctor`")
    facts = parse_checks(r.stdout)

    checks = []
    checks.append(_tool_check(tool, health))
    uploads, input_checks = _input_checks(tool, params, remote, facts, pending)
    checks += input_checks
    checks.append(_rundir_check(run_dir, facts))
    checks += _dir_param_checks(paths, facts, pending)
    checks.append(_space_check(facts))
    gpu_type, gpu_n = gpu_request(sl)
    want_h = hours(sl.get("time"))
    gpu_hours = round((want_h or 0) * max(1, gpu_n), 1) if sl["gpu"] else 0.0
    if sl["gpu"]:
        checks.append(_gpu_jobs_check(facts["mine"]))
        checks.append(_gpu_idle_check(facts["nodes"], gpu_type, gpu_n))
        checks.append(_gpu_hours_check(gpu_hours, want_h, gpu_type, gpu_n))
    hist = history(runs, tool)
    return {
        "ok": not any(c["status"] == "fail" for c in checks),
        "tool": tool, "run_id": run_id, "run_dir": run_dir, "script": script, "plan_token": digest(script),
        "uploads": uploads, "slurm": sl, "checks": checks,
        "confirm_required": any(c["confirm"] for c in checks),
        "estimate": {"requested_hours": round(want_h, 2) if want_h else None, "gpu_hours": gpu_hours,
                     "gpu_type": gpu_type, "gpu_count": gpu_n, "history": hist},
        "capacity": gpu_capacity(facts["nodes"], gpu_type) if sl["gpu"] else None,
        "my_jobs": facts["mine"], "space": facts["space"],
    }


def _tool_check(tool, health):
    if not health:
        return _check("tool_access", "Tool access", "unknown",
                      "access was not checked for this plan", "open the Tools screen to run a health check")
    st = (health.get("tools", {}).get(tool) or {}).get("status", "unwired")
    if st == "ok":
        return _check("tool_access", "Tool access", "pass", "%s is installed and usable by you" % tool)
    probs = (health.get("tools", {}).get(tool) or {}).get("problems", [])
    # api.health cannot tell "the check said nothing" from "every path is missing": both leave the
    # paths UNCHECKED. For a plan that difference decides between refusing and warning, so a verdict
    # nobody gave is reported as unknown rather than as a failure the user cannot act on.
    if st in ("missing", "blocked") and probs and all(p.get("status") == "UNCHECKED" for p in probs):
        return _check("tool_access", "Tool access", "unknown",
                      "the health check returned no verdict for %s" % tool,
                      "open the Tools screen and refresh, then read the reason there")
    # The cause and the action come from api.health, which built them from the failure, the owner of
    # the directory where the permission stops, and the registry. The preflight does not write its own
    # version: the screen that refuses the run and the screen that lists the tools must say the same
    # thing, or the person is left deciding which of the two to believe.
    # Fall back to computing it here if the caller handed over a health dict that predates advice:
    # it is a pure function of the problems, so the only thing lost is the owner the cluster found.
    adv = ((health.get("tools", {}).get(tool) or {}).get("advice")
           or advice.for_tool(tool, st, probs) or {})
    detail = "; ".join("%s %s" % (p.get("status"), p.get("path")) for p in probs[:3]) or st
    if adv.get("cause"):
        detail = adv["cause"] + (" (%s)" % adv["path"] if adv.get("path") else "")
    hint = adv.get("action", "")
    if adv.get("instead"):
        hint += "  Usable instead: %s." % ", ".join(adv["instead"])
    return _check("tool_access", "Tool access", "fail", "%s is %s: %s" % (tool, st, detail), hint)


def _input_checks(tool, params, remote, facts, pending=None):
    """One check per file parameter, plus the upload list with real sizes."""
    uploads, out, pending = [], [], dict(pending or {})
    fp = getattr(ADAPTERS.get(tool), "FILE_PARAMS", []) if tool in ADAPTERS else []
    for k in fp:
        v = params.get(k)
        if not v:
            continue
        if os.path.exists(v):
            size = _local_size(v)
            uploads.append({"param": k, "local": v, "remote": remote.get(k), "bytes": size,
                            "kind": "dir" if os.path.isdir(v) else "file"})
            out.append(_check("input_" + k, "Input %s" % k, "pass",
                              "%s (%s) will be uploaded" % (os.path.basename(v), _human(size))))
        elif v.startswith("/"):
            info = facts["paths"].get(v)
            if (not info or info["kind"] == "missing") and v in pending:
                # Not missing: not written yet. A chained stage's input is produced by an earlier
                # stage of the same chain, and reporting it as an error would train people to
                # submit chains with a red check showing.
                out.append(_check("input_" + k, "Input %s" % k, "pass",
                                  "%s does not exist yet: %s" % (v, pending[v])))
            elif not info or info["kind"] == "missing":
                out.append(_check("input_" + k, "Input %s" % k, "fail",
                                  "%s is not on this computer and not on the cluster" % v,
                                  "check the path, or pick a local file to upload"))
            else:
                out.append(_check("input_" + k, "Input %s" % k, "pass",
                                  "%s is already on the cluster (%s), it will be used in place"
                                  % (v, "%s entries" % info["size"] if info["kind"] == "dir"
                                     else _human(info["size"]))))
        else:
            out.append(_check("input_" + k, "Input %s" % k, "fail",
                              "%r is neither a file on this computer nor an absolute cluster path" % v,
                              "use the full path"))
    return uploads, out


def _local_size(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _human(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.0f %s" % (n, unit) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0


def _rundir_check(run_dir, facts):
    info = facts["paths"].get(run_dir)
    if not info or info["kind"] == "missing":
        return _check("run_dir", "Output directory", "pass", "%s is new and will be created" % run_dir)
    if info["kind"] == "dir" and info["size"] == 0:
        return _check("run_dir", "Output directory", "pass", "%s exists and is empty" % run_dir)
    return _check("run_dir", "Output directory", "fail",
                  "%s already exists and holds %s entries" % (run_dir, info["size"]),
                  "a run id carries the time to the second, so this means an id was reused; use a label")


def _dir_param_checks(paths, facts, pending=None):
    """A populated output directory is how several tools exit 0 having done nothing.

    BindCraft is the one that was actually caught by this: it prints "Target number of designs
    reached!" and stops, which reads exactly like a pass. Warn, never fail: re-using a directory on
    purpose is legitimate.
    """
    out, pending = [], dict(pending or {})
    for kind, path in paths:
        if kind != "dir":
            continue
        info = facts["paths"].get(path) or {"kind": "missing", "size": 0}
        if path in pending and info["kind"] == "missing":
            out.append(_check("dir_" + path, "Directory %s" % path, "pass",
                              "does not exist yet: %s" % pending[path]))
        elif info["kind"] == "dir" and info["size"]:
            out.append(_check("dir_" + path, "Directory %s" % path, "warn",
                              "already holds %s entries" % info["size"],
                              "some tools stop early when their output directory is not empty, and that "
                              "looks like success; point this at an empty directory to be sure", confirm=True))
        else:
            out.append(_check("dir_" + path, "Directory %s" % path, "pass",
                              "empty or new" if info["kind"] != "file" else "exists as a file"))
    return out


def _space_check(facts):
    sp = facts["space"]
    if not sp or sp.get("avail_gb") is None:
        return _check("space", "Free space", "unknown", "df said nothing about the runs directory")
    gb, mnt = sp["avail_gb"], sp["mount"]
    if gb < NO_SPACE_GB:
        return _check("space", "Free space", "fail", "only %.1f GB free on %s" % (gb, mnt),
                      "free space before submitting; a job that fills the filesystem affects the whole lab")
    if gb < LOW_SPACE_GB:
        return _check("space", "Free space", "warn", "%.1f GB free on %s" % (gb, mnt),
                      "that is little for a design run", confirm=True)
    return _check("space", "Free space", "pass", "%.1f GB free on %s" % (gb, mnt),
                  "this is the filesystem, not your group quota, which df cannot see")


def _gpu_jobs_check(mine):
    gpu = [j for j in mine if _gres_count(j["gres"]) or "gpu" in j["gres"].lower()]
    run = [j for j in gpu if j["state"] == "RUNNING"]
    if not gpu:
        return _check("gpu_jobs", "Your GPU jobs", "pass", "you have no GPU jobs queued or running")
    msg = "%s GPU job(s) of yours: %s running, %s waiting (%s)" % (
        len(gpu), len(run), len(gpu) - len(run), ", ".join(j["job_id"] for j in gpu[:6]))
    if len(gpu) > MAX_QUIET_GPU_JOBS:
        return _check("gpu_jobs", "Your GPU jobs", "warn", msg,
                      "dhvi-gpu is shared by the whole DHVI; one more job makes everyone else wait longer",
                      confirm=True)
    return _check("gpu_jobs", "Your GPU jobs", "pass", msg)


def _gpu_idle_check(nodes, gpu_type, want):
    cap = gpu_capacity(nodes, gpu_type)
    if not nodes:
        return _check("gpu_idle", "GPU availability", "unknown", "sinfo returned nothing for this partition")
    if not gpu_type:
        return _check("gpu_idle", "GPU availability", "pass", "no GPU type requested")
    if cap["total"] == 0:
        others = ", ".join(sorted(cap["by_type"])) or "none"
        return _check("gpu_idle", "GPU availability", "fail",
                      "this partition has no %s at all" % gpu_type,
                      "types it does have: %s; change gres in the Slurm fold" % others)
    if cap["idle"] >= max(1, want):
        return _check("gpu_idle", "GPU availability", "pass",
                      "%s of %s %s idle now" % (cap["idle"], cap["total"], gpu_type))
    free = [t for t, v in sorted(cap["by_type"].items()) if v["idle"] >= max(1, want) and t != gpu_type]
    return _check("gpu_idle", "GPU availability", "warn",
                  "no %s free right now (%s of %s busy)" % (gpu_type, cap["total"] - cap["idle"], cap["total"]),
                  ("idle right now: %s. Changing gres in the Slurm fold starts sooner." % ", ".join(free)) if free
                  else "every GPU in the partition is busy, so the job will wait in the queue")


def _gpu_hours_check(gpu_hours, want_h, gpu_type, gpu_n):
    if want_h is None:
        return _check("gpu_hours", "Reserved GPU time", "unknown", "the walltime could not be read")
    msg = "%.1f GPU-hours reserved (%s x %s for %.1f h)" % (gpu_hours, gpu_n, gpu_type or "gpu", want_h)
    if gpu_hours > MAX_QUIET_GPU_HOURS:
        return _check("gpu_hours", "Reserved GPU time", "warn", msg,
                      "the walltime is a reservation, not an estimate: ask for what the job needs, "
                      "because a long limit is scheduled later and blocks the GPU if the job hangs",
                      confirm=True)
    return _check("gpu_hours", "Reserved GPU time", "pass", msg)


def digest(script):
    """The plan token: sha256 of the exact script text. Submit re-renders and compares."""
    return hashlib.sha256(script.encode("utf-8")).hexdigest()


def summary_json(p):
    """A plan as a compact JSON line, for the audit log and for `launch.py plan --json`."""
    keep = ("tool", "run_id", "run_dir", "plan_token", "ok", "confirm_required")
    return json.dumps(dict({k: p[k] for k in keep},
                           checks={c["id"]: c["status"] for c in p["checks"]}), sort_keys=True)

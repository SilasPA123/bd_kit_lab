#!/usr/bin/env python3
"""Read-only command line over plain/api.py: what is running, what finished, what a run printed.

    python plain_api.py me                       # who/where this profile points at (no cluster call)
    python plain_api.py health                   # which tools YOU can use, and for each one that you
                                                 # cannot, why and what to do (one read-only ssh call)
    python plain_api.py runs [--days 14] [--limit 30]
    python plain_api.py queue                    # who holds the GPU partition right now
    python plain_api.py log <run_id> [--lines 80]
    python plain_api.py script <run_id>          # the exact sbatch that was submitted
    python plain_api.py outputs <run_id>         # files in the run's out/ with sizes (read-only)
    python plain_api.py fetch <run_id> [--dest outputs] [--max-mb 500] [--only "*.csv"]   # download to THIS machine

Output is JSON on stdout; errors are JSON {code, message, hint} with a non-zero exit. Every call that reaches the
cluster goes through ReadOnlyTransport (only squeue, sacct and `bash -s` scripts without write verbs), except `fetch`,
which is a plain scp DOWNLOAD of one run's out/ directory after a size check. Nothing here submits, cancels or writes
on the cluster. Submitting is `launch.py run ... --submit`, a separate and deliberate step.
"""
import argparse
import fnmatch
import json
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from plain import api, core                                           # noqa: E402
from plain.transport import ReadOnlyTransport, SshTransport           # noqa: E402


def _emit(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def _run_out(prof, run_id):
    return api._run_dir(prof, run_id) + "/out"                        # validates the id before it reaches a command


def outputs(prof, tr, run_id):
    d = _run_out(prof, run_id)
    # one file per line: size in bytes, then the path relative to out/. find and sort write nothing.
    script = ('if [ -d %s ]; then cd %s && find . -type f -printf "%%s %%P\\n" | sort -k2 | head -2000; '
              'else echo NO_OUT; fi\n') % (shlex.quote(d), shlex.quote(d))
    r = tr.run("bash -s", stdin=script)
    if r.returncode != 0:
        raise api.ApiError("cluster_unreachable", (r.stderr or r.stdout).strip()[:200], "run `python launch.py doctor`")
    if r.stdout.startswith("NO_OUT"):
        return {"run_id": run_id, "found": False, "files": []}
    files = []
    for line in r.stdout.splitlines():
        size, _, name = line.partition(" ")
        if size.isdigit() and name:
            files.append({"path": name, "bytes": int(size)})
    return {"run_id": run_id, "found": True, "n_files": len(files), "total_bytes": sum(f["bytes"] for f in files),
            "files": files, "truncated_at_2000": len(files) >= 2000}


def fetch(prof, tr, run_id, dest, max_mb, only):
    listing = outputs(prof, tr, run_id)
    if not listing["found"]:
        raise api.ApiError("no_outputs", "run %s has no out/ directory yet" % run_id, "check `log %s`" % run_id)
    files = [f for f in listing["files"]
             if not only or fnmatch.fnmatch(f["path"], only) or fnmatch.fnmatch(Path(f["path"]).name, only)]
    mb = sum(f["bytes"] for f in files) / 1e6
    if mb > max_mb:
        raise api.ApiError("too_big", "%.0f MB selected, limit is %d MB" % (mb, max_mb),
                           "narrow with --only '*.csv', or raise --max-mb after checking free disk space here")
    target = Path(dest) / run_id
    target.mkdir(parents=True, exist_ok=True)
    s, opts = core._ssh_base(prof)
    remote = "%s@%s:%s" % (s["user"], s["host"], _run_out(prof, run_id))
    if only:
        # one scp per selected file keeps the pattern semantics identical on every platform
        for f in files:
            local = target / f["path"]
            local.parent.mkdir(parents=True, exist_ok=True)
            r = subprocess.run(["scp"] + opts + ["%s/%s" % (remote, f["path"]), str(local)], capture_output=True, text=True)
            if r.returncode:
                raise api.ApiError("scp_failed", r.stderr.strip()[:200], "check ssh with `python launch.py doctor`")
        return {"run_id": run_id, "dest": str(target), "files": len(files), "mb": round(mb, 2)}
    r = subprocess.run(["scp", "-r"] + opts + [remote + "/.", str(target)], capture_output=True, text=True)
    if r.returncode:
        raise api.ApiError("scp_failed", r.stderr.strip()[:200], "check ssh with `python launch.py doctor`")
    return {"run_id": run_id, "dest": str(target), "files": listing["n_files"], "mb": round(mb, 2)}


def main(argv=None, transport=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("me"); sub.add_parser("health"); sub.add_parser("queue")
    p = sub.add_parser("runs"); p.add_argument("--days", type=int, default=14); p.add_argument("--limit", type=int, default=30)
    p = sub.add_parser("log"); p.add_argument("run_id"); p.add_argument("--lines", type=int, default=80)
    p = sub.add_parser("script"); p.add_argument("run_id")
    p = sub.add_parser("outputs"); p.add_argument("run_id")
    p = sub.add_parser("fetch"); p.add_argument("run_id"); p.add_argument("--dest", default="outputs")
    p.add_argument("--max-mb", type=int, default=500); p.add_argument("--only")
    a = ap.parse_args(argv)
    prof = core.load_profile(a.profile)
    tr = transport or ReadOnlyTransport(SshTransport(prof))
    try:
        if a.cmd == "me":
            _emit({"user": prof["ssh"]["user"], "host": prof["ssh"]["host"], "partition": prof["slurm"]["partition"],
                   "runs_dir": prof["runs"]["base_dir"], "scratch_dir": prof["runs"]["scratch_dir"]})
        elif a.cmd == "health":
            _emit(api.health(prof, tr))
        elif a.cmd == "runs":
            _emit(api.list_runs(prof, tr, days=a.days, limit=a.limit))
        elif a.cmd == "queue":
            _emit(api.queue_overview(prof, tr))
        elif a.cmd == "log":
            _emit(api.tail_log(prof, tr, a.run_id, lines=a.lines))
        elif a.cmd == "script":
            _emit(api.run_script(prof, tr, a.run_id))
        elif a.cmd == "outputs":
            _emit(outputs(prof, tr, a.run_id))
        elif a.cmd == "fetch":
            _emit(fetch(prof, tr, a.run_id, a.dest, a.max_mb, a.only))
    except api.ApiError as e:
        _emit(e.to_dict())
        return 2
    except PermissionError as e:                                       # ReadOnlyTransport refusing something
        _emit({"code": "read_only_refused", "message": str(e), "hint": "this CLI never writes to the cluster"})
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())

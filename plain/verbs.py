"""The three verbs every front door needs, over functions that were already there. Stdlib only.

`runs`, `download` and `cancel` existed as working functions and as routes in the lab console, and
not as commands. Measured on 2026-11-24: the five pipelines each hand-rolled their own
(`bd_funnel/launch_opt.py` alone is 6393 lines) and the two toolbox front doors had none of the
three, so the one place the shared functions live was the one place you could not reach them from a
terminal. Each verb here is the ready function plus the printing:

    runs      -> api.list_runs          read-only
    download  -> outputs.fetch          reads on the cluster, writes only on this machine
    cancel    -> submit.cancel          the only one that writes on the cluster, so it confirms

`add_to(sub)` registers all three, so a launcher gets them in one line and they cannot drift apart
between launchers. The transports are the kit's own seams, picked per verb rather than per file:
`runs` and `download` get a `ReadOnlyTransport` that refuses anything that could write, and only
`cancel` is handed a Writer.

Each verb takes its seams as arguments with a real default, which is what makes them testable: a
launcher calls `a.fn(a, prof)` and gets ssh, a test passes `FakeTransport` and `FakeWriter` and
cannot reach ssh, scp, sbatch or scancel even by mistake. Building them inside would have meant a
test of these three had to touch the cluster, and in this lab a parsing test once submitted a job.
"""
from __future__ import print_function

import sys

from . import api, outputs, submit
from .transport import ReadOnlyTransport, SshTransport


def _read_only(prof):
    return ReadOnlyTransport(SshTransport(prof))


def _fail(exc):
    """One shape for a refusal: the message, then what to do about it.

    Both `api.ApiError` and `submit.SubmitError` carry `.message` and `.hint`, and the hint is the
    half that says what to do, so printing only `str(exc)` would drop it.
    """
    hint = getattr(exc, "hint", "")
    sys.exit("%s%s" % (getattr(exc, "message", None) or exc,
                       ("\n  -> %s" % hint) if hint else ""))


# ------------------------------------------------------------------ runs
def cmd_runs(a, prof, transport=None):
    try:
        rows = api.list_runs(prof, transport or _read_only(prof), days=a.days, limit=a.limit)
    except api.ApiError as exc:
        _fail(exc)
    if not rows:
        print("no jobs in the last %d day(s)" % a.days)
        return
    print("%-26s %-9s %-14s %-11s %-9s %s" % ("RUN", "JOB", "TOOL", "STATE", "ELAPSED", "KIND"))
    for r in rows:
        if a.kind and r["kind"] != a.kind:
            continue
        print("%-26s %-9s %-14s %-11s %-9s %s"
              % (r["run_id"][:26], r["job_id"], r["tool"][:14], r["state"], r["elapsed"],
                 r["kind"]))
    print("\n%d row(s). `kind` says what is really on the cluster: a run has a log and a script "
          "here,\nmaintenance and external jobs do not." % len(rows))


# ------------------------------------------------------------------ download
def cmd_download(a, prof, transport=None, fetcher=None):
    try:
        listed = outputs.listing(prof, transport or _read_only(prof), a.run_id)
    except api.ApiError as exc:
        _fail(exc)
    if not listed["exists"]:
        sys.exit("%s has no out/ directory on the cluster" % a.run_id)
    files = listed["files"]
    if a.kind:
        files = [f for f in files if f["kind"] == a.kind]
    chosen = [f["path"] for f in files] if (a.all or a.kind) else list(a.path or [])
    if not chosen:
        # Listing IS the useful default: a design run's out/ is routinely gigabytes, and a verb
        # that starts copying all of it because no path was given is a verb used once.
        print("%s: %d file(s), %.1f MB%s"
              % (a.run_id, listed["n_files"], listed["total_bytes"] / 1048576.0,
                 "  (listing truncated)" if listed["truncated"] else ""))
        for f in files[: a.limit]:
            print("  %-9s %9.1f KB  %s" % (f["kind"], f["bytes"] / 1024.0, f["path"]))
        print("\npass --path <one of these> (repeatable), or --kind structure, or --all")
        return
    try:
        got = outputs.fetch(prof, a.run_id, listed["files"], chosen,
                            fetcher or outputs.SshFetcher(prof),
                            allow_big=a.allow_big, dest=a.dest)
    except api.ApiError as exc:
        _fail(exc)
    print("%d file(s), %.1f MB -> %s" % (len(got["fetched"]), got["bytes"] / 1048576.0, got["dir"]))
    for f in got["failed"]:
        print("  FAILED %s: %s" % (f["path"], f["error"]))


# ------------------------------------------------------------------ cancel
def cmd_cancel(a, prof, transport=None, writer=None, log=None):
    """The one verb here that writes on the cluster, so it describes the job and then asks.

    The queue is read twice on purpose. `submit.cancel` proves ownership itself and must keep
    doing so, and describing the job beforehand needs the same row: a job that finished between
    the description and the yes should be reported as "not cancellable", not cancelled by id.
    """
    transport = transport or _read_only(prof)
    try:
        job = submit.owned_job(prof, transport, a.job_id)
    except submit.SubmitError as exc:
        _fail(exc)
    if not job:
        sys.exit("job %s is not one of your queued or running jobs\n"
                 "  -> it may have finished already, or it belongs to someone else" % a.job_id)
    print("would scancel job %s: %s, %s, on %s"
          % (job["job_id"], job["name"], job["state"], job["partition"]))
    if not a.yes:
        print("\nnothing was cancelled. Re-run with --yes to do it.")
        return
    try:
        # `log` is a parameter for the same reason the writer is: the audit log is the record of
        # what was really done on the cluster, and a test that appends an invented "cancelled job
        # 62160006" to it has corrupted the one file you would consult afterwards. This one did,
        # before the parameter existed.
        out = submit.cancel(a.job_id, prof, transport, writer or submit.SshWriter(prof),
                            run_id=a.run_id, log=log)
    except submit.SubmitError as exc:
        _fail(exc)
    print(out["message"])


# ------------------------------------------------------------------ wiring
def add_to(sub):
    """Register all three on an argparse subparsers object. Returns the parsers, for a launcher
    that wants to add something of its own to one."""
    p_runs = sub.add_parser("runs", help="every job of yours on the cluster lately (read-only)")
    p_runs.add_argument("--days", type=int, default=7)
    p_runs.add_argument("--limit", type=int, default=200)
    p_runs.add_argument("--kind", choices=["run", "maintenance", "external"])
    p_runs.set_defaults(fn=cmd_runs)

    p_dl = sub.add_parser("download", help="list a run's outputs, or fetch the ones you name")
    p_dl.add_argument("run_id")
    p_dl.add_argument("--path", action="append", help="a path as the listing prints it; repeatable")
    p_dl.add_argument("--kind", choices=["structure", "sequence", "metrics", "log", "other"],
                      help="fetch every file of this kind")
    p_dl.add_argument("--all", action="store_true", help="fetch everything (still size-checked)")
    p_dl.add_argument("--allow-big", action="store_true",
                      help="allow a fetch over %.0f MB" % (outputs.MAX_FETCH_BYTES / 1048576.0))
    p_dl.add_argument("--dest", help="where to put them (default: outputs/<run_id>/)")
    p_dl.add_argument("--limit", type=int, default=60, help="how many files to list")
    p_dl.set_defaults(fn=cmd_download)

    p_c = sub.add_parser("cancel", help="scancel one of your jobs (describes it first, needs --yes)")
    p_c.add_argument("job_id")
    p_c.add_argument("--run-id", help="recorded in the audit log; a job's NAME is not a run id")
    p_c.add_argument("--yes", action="store_true", help="actually cancel")
    p_c.set_defaults(fn=cmd_cancel)
    return {"runs": p_runs, "download": p_dl, "cancel": p_c}

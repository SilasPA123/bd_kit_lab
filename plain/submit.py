"""Send a reviewed plan. The only part of this kit that writes on the cluster. Stdlib only.

Step 4 of docs/GUI_SPEC.md. The rule the whole design exists for: nothing is submitted that the user
has not seen. So a submit does not take a tool and a parameter set, it takes the token of a plan that
was already shown, and it sends the script that plan described, re-rendered and compared hash for hash.

    plan  -> PlanStore.remember()  -> the review screen -> submit(token, confirm=True)

Writing goes through a `Writer`, not through a Transport: `ReadOnlyTransport` refuses every verb this
needs, which is the point, and the read path must stay provably unable to write. A test passes
`FakeWriter`, so no test can reach ssh, scp or sbatch.
"""
import json
import os
import re
import shlex
import threading
import time

from . import api, core
from .plan import digest

JOB_ID_RE = re.compile(r"(\d+)")
MAX_REMEMBERED = 64


class SubmitError(api.ApiError):
    pass


# ------------------------------------------------------------------ writers
class Writer(object):
    """The three things a submit does. Nothing else may write."""

    def mkdir(self, path):
        raise NotImplementedError

    def upload(self, local, remote, recursive=False):
        raise NotImplementedError

    def send(self, run_dir, script):
        """Write job.sbatch into run_dir and sbatch it. Returns the raw sbatch output."""
        raise NotImplementedError


class SshWriter(Writer):
    def __init__(self, prof):
        self.prof = prof

    def mkdir(self, path):
        r = core.ssh(self.prof, "mkdir -p %s" % shlex.quote(path))
        if r.returncode:
            raise SubmitError("mkdir_failed", "could not create %s: %s" % (path, (r.stderr or "").strip()[:200]))

    def upload(self, local, remote, recursive=False):
        r = core.scp_up(self.prof, local, remote, recursive=recursive)
        if r.returncode:
            raise SubmitError("upload_failed", "could not upload %s: %s" % (local, (r.stderr or "").strip()[:200]))

    def send(self, run_dir, script):
        q = shlex.quote(run_dir)
        r = core.ssh(self.prof, "cat > %s/job.sbatch && cd %s && sbatch job.sbatch" % (q, q), stdin=script)
        if r.returncode:
            raise SubmitError("sbatch_failed", "sbatch refused the job: %s"
                              % ((r.stderr or r.stdout) or "").strip()[:300],
                              "the script is in the plan; nothing was queued")
        return (r.stdout or "").strip()


class FakeWriter(Writer):
    """Test double. Records what would have been done; never touches anything."""

    def __init__(self, job_id="123456", fail=None):
        self.calls, self.job_id, self.fail = [], job_id, fail

    def mkdir(self, path):
        self.calls.append(("mkdir", path))
        if self.fail == "mkdir":
            raise SubmitError("mkdir_failed", "no")

    def upload(self, local, remote, recursive=False):
        self.calls.append(("upload", str(local), remote))
        if self.fail == "upload":
            raise SubmitError("upload_failed", "no")

    def send(self, run_dir, script):
        self.calls.append(("send", run_dir, script))
        if self.fail == "send":
            raise SubmitError("sbatch_failed", "no")
        return "Submitted batch job %s" % self.job_id


# ------------------------------------------------------------------ the plans that may be submitted
class PlanStore(object):
    """Plans this process has shown, by token. In memory on purpose: a plan describes the cluster as
    it was a moment ago, and a token that outlived the process would be a promise nobody checked.

    It is also what makes a submit idempotent: the same token twice returns the first job id instead
    of queueing a second job, which is what a double click or a retried request looks like.
    """

    def __init__(self, limit=MAX_REMEMBERED):
        self._d, self._order, self._limit = {}, [], limit
        self._lock = threading.Lock()

    def remember(self, p, params, overrides):
        with self._lock:
            self._d[p["plan_token"]] = {
                "tool": p["tool"], "run_id": p["run_id"], "run_dir": p["run_dir"], "params": dict(params),
                "overrides": dict(overrides or {}), "script": p["script"], "uploads": list(p["uploads"]),
                "confirm_required": p["confirm_required"], "ok": p["ok"], "at": time.time(), "job_id": None,
                "checks": [{"id": c["id"], "status": c["status"]} for c in p["checks"]],
            }
            self._order.append(p["plan_token"])
            while len(self._order) > self._limit:
                self._d.pop(self._order.pop(0), None)
            return self._d[p["plan_token"]]

    def get(self, token):
        with self._lock:
            return self._d.get(token)

    def mark(self, token, job_id):
        with self._lock:
            if token in self._d:
                self._d[token]["job_id"] = job_id


# ------------------------------------------------------------------ the audit log
def audit(path, entry):
    """One JSON line per submit, locally. Appended before the job id is known and again after, so a
    submit that crashed between sbatch and the reply still left a trace of having been attempted."""
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(entry, at=time.strftime("%Y-%m-%dT%H:%M:%S")), sort_keys=True) + "\n")
    except OSError:
        pass          # a log that cannot be written must not stop a job the user approved


def audit_path(prof=None):
    return str(core.ROOT / "audit.log")


# ------------------------------------------------------------------ submit
def submit(token, store, prof, writer, confirm=False, log=None):
    """Send the plan `token` describes. Refuses anything else.

    The parameters are NOT taken from the caller: they come from the stored plan, which is the version
    the user reviewed. The script is then re-rendered from them and compared with the token, so a
    change to an adapter or a profile between plan and submit is caught too.
    """
    rec = store.get(token)
    if not rec:
        raise SubmitError("no_such_plan", "this plan is not known to this server any more",
                          "plans live in memory; check the cluster again and submit the new plan")
    if rec["job_id"]:
        return {"ok": True, "submitted": False, "already": True, "job_id": rec["job_id"],
                "run_id": rec["run_id"], "run_dir": rec["run_dir"],
                "message": "this plan was already submitted as job %s" % rec["job_id"]}
    if not rec["ok"]:
        raise SubmitError("plan_failed_checks", "this plan had a failing check and cannot be submitted",
                          "fix what the check reported, then check the cluster again")
    if rec["confirm_required"] and not confirm:
        raise SubmitError("confirmation_required", "this plan needs an explicit confirmation",
                          "something in it affects other people on the partition")
    remote = core.prepare_files(rec["tool"], rec["params"], prof, rec["run_dir"], upload=False)
    script = core.render_sbatch(rec["tool"], remote, prof, rec["run_dir"], dict(rec["overrides"]))
    if digest(script) != token:
        raise SubmitError("plan_changed", "the script no longer matches the plan you reviewed",
                          "something changed since: check the cluster again and review the new plan")

    entry = {"run_id": rec["run_id"], "tool": rec["tool"], "token": token[:16],
             "user": prof["ssh"]["user"], "run_dir": rec["run_dir"], "event": "submitting"}
    log = log or audit_path(prof)
    audit(log, entry)
    writer.mkdir(rec["run_dir"] + "/inputs")
    for u in rec["uploads"]:
        writer.upload(u["local"], u["remote"], recursive=os.path.isdir(u["local"]))
    out = writer.send(rec["run_dir"], script)
    m = JOB_ID_RE.search(out or "")
    job_id = m.group(1) if m else None
    store.mark(token, job_id)
    audit(log, dict(entry, event="submitted", job_id=job_id, sbatch=out))
    return {"ok": True, "submitted": True, "already": False, "job_id": job_id, "run_id": rec["run_id"],
            "run_dir": rec["run_dir"], "message": out}

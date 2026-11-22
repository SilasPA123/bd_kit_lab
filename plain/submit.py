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

    def send(self, run_dir, script, dependency=None):
        """Write job.sbatch into run_dir and sbatch it. Returns the raw sbatch output.

        `dependency` is a job id this one waits for, and it is passed to sbatch rather than written
        into the script: the id does not exist when the script is rendered and reviewed, and the
        plan's hash is of the script. See `submit_chain`.
        """
        raise NotImplementedError

    def put_text(self, remote_path, text):
        """Write a small text file. Used for plain.json, the record a re-run is rebuilt from."""
        raise NotImplementedError

    def cancel(self, job_id):
        """scancel one job. The caller has already checked it belongs to this user."""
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

    def send(self, run_dir, script, dependency=None):
        q = shlex.quote(run_dir)
        # afterok, not afterany: a stage whose input was never produced must not run at all. SLURM
        # then leaves it as DependencyNeverSatisfied and cancels it, which is the correct end.
        dep = ("--dependency=afterok:%s " % shlex.quote(str(dependency))) if dependency else ""
        r = core.ssh(self.prof, "cat > %s/job.sbatch && cd %s && sbatch %sjob.sbatch" % (q, q, dep),
                     stdin=script)
        if r.returncode:
            raise SubmitError("sbatch_failed", "sbatch refused the job: %s"
                              % ((r.stderr or r.stdout) or "").strip()[:300],
                              "the script is in the plan; nothing was queued")
        return (r.stdout or "").strip()

    def put_text(self, remote_path, text):
        r = core.ssh(self.prof, "cat > %s" % shlex.quote(remote_path), stdin=text)
        if r.returncode:
            raise SubmitError("write_failed", "could not write %s: %s"
                              % (remote_path, (r.stderr or "").strip()[:200]))

    def cancel(self, job_id):
        r = core.ssh(self.prof, "scancel %s" % shlex.quote(str(job_id)))
        if r.returncode:
            raise SubmitError("cancel_failed", "scancel refused: %s" % (r.stderr or r.stdout).strip()[:200])
        return (r.stdout or "").strip()


class FakeWriter(Writer):
    """Test double. Records what would have been done; never touches anything."""

    def __init__(self, job_id="123456", fail=None, job_ids=None):
        self.calls, self.job_id, self.fail = [], job_id, fail
        # A chain submits several jobs, and each one needs its own id for the next one to depend on.
        self.job_ids = list(job_ids or [])
        self.fail_after = None          # stage index after which `fail` starts applying

    def mkdir(self, path):
        self.calls.append(("mkdir", path))
        if self.fail == "mkdir":
            raise SubmitError("mkdir_failed", "no")

    def upload(self, local, remote, recursive=False):
        self.calls.append(("upload", str(local), remote))
        if self.fail == "upload":
            raise SubmitError("upload_failed", "no")

    def send(self, run_dir, script, dependency=None):
        sent = len([c for c in self.calls if c[0] == "send"])
        self.calls.append(("send", run_dir, script, dependency))
        if self.fail == "send" and (self.fail_after is None or sent >= self.fail_after):
            raise SubmitError("sbatch_failed", "no")
        return "Submitted batch job %s" % (self.job_ids[sent] if sent < len(self.job_ids)
                                           else self.job_id)

    def put_text(self, remote_path, text):
        self.calls.append(("put_text", remote_path, text))
        if self.fail == "put_text":
            raise SubmitError("write_failed", "no")

    def cancel(self, job_id):
        self.calls.append(("cancel", str(job_id)))
        if self.fail == "cancel":
            raise SubmitError("cancel_failed", "no")
        return ""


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
                # A chained stage carries its conversion step and the stage it follows. Both come
                # from the plan, never from a later request: the conversion is part of the script
                # that was reviewed, and re-rendering it from anything else would break the hash.
                "prelude": list((p.get("link") or {}).get("prelude") or []) or None,
                "stage": p.get("stage"), "after": p.get("after"),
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
def submit(token, store, prof, writer, confirm=False, log=None, dependency=None):
    """Send the plan `token` describes. Refuses anything else.

    The parameters are NOT taken from the caller: they come from the stored plan, which is the version
    the user reviewed. The script is then re-rendered from them and compared with the token, so a
    change to an adapter or a profile between plan and submit is caught too.

    `dependency` is a job id to wait for and goes to sbatch, not into the script, so the hash still
    matches. A chained stage's conversion step is not a parameter here: it was stored with the plan,
    and is re-rendered from the stored copy, so this function still sends only what was reviewed.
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
    script = core.render_sbatch(rec["tool"], remote, prof, rec["run_dir"], dict(rec["overrides"]),
                                prelude=rec.get("prelude"))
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
    # Written BEFORE sbatch, so a failure here costs nothing: nothing is queued yet. Afterwards it
    # could not be allowed to fail, because the job would already be running. This is the only record
    # of what a run was asked to do: job.sbatch holds the rendered command lines, not the parameters,
    # and reconstructing `-p contigs=...` from a shell line is guesswork.
    writer.put_text(rec["run_dir"] + "/plain.json", json.dumps(
        {"run_id": rec["run_id"], "tool": rec["tool"], "params": rec["params"],
         "overrides": rec["overrides"], "plan_token": token, "user": prof["ssh"]["user"],
         "uploads": [{"param": u["param"], "remote": u["remote"]} for u in rec["uploads"]],
         # Present whenever this run is part of a chain, dependency or not: stage 1 has nothing to
         # wait for and is still a stage, and a re-run has to know that before it re-plans the rest.
         "chain": ({"stage": rec.get("stage"), "after": rec.get("after"), "dependency": dependency}
                   if rec.get("stage") is not None else None)},
        indent=1, sort_keys=True) + "\n")
    out = writer.send(rec["run_dir"], script, dependency=dependency)
    m = JOB_ID_RE.search(out or "")
    job_id = m.group(1) if m else None
    store.mark(token, job_id)
    audit(log, dict(entry, event="submitted", job_id=job_id, sbatch=out))
    return {"ok": True, "submitted": True, "already": False, "job_id": job_id, "run_id": rec["run_id"],
            "run_dir": rec["run_dir"], "message": out}


# ------------------------------------------------------------------ cancel and re-run (step 7)
def owned_job(prof, transport, job_id):
    """The queue row for `job_id` IF it belongs to this user and is still queued or running.

    `-j` and `-u` together: asking squeue for a job id alone would happily describe somebody else's
    job, and a cancel route must never act on one. A job that has already finished is not here, which
    is why "nothing to cancel" and "not yours" are the same refusal from the outside: both mean this
    user cannot cancel that id now.
    """
    if not str(job_id).isdigit():
        raise SubmitError("bad_job_id", "a job id is a number, got %r" % (job_id,))
    r = transport.run("squeue -h -j %s -u %s -o %s"
                      % (shlex.quote(str(job_id)), shlex.quote(prof["ssh"]["user"]),
                         shlex.quote("%i|%T|%j|%P")))
    # squeue exits non-zero for an id that no longer exists, which is not an error here.
    for line in (r.stdout or "").splitlines():
        f = line.split("|")
        if len(f) >= 4 and f[0] == str(job_id):
            return {"job_id": f[0], "state": f[1], "name": f[2], "partition": f[3]}
    return None


def cancel(job_id, prof, transport, writer, log=None, run_id=None):
    """scancel one of this user's queued or running jobs, after proving it is theirs.

    `run_id` is passed in rather than taken from the queue row: a job's NAME is `plain_<tool>`, which
    is not a run id, and the first version wrote that name into the audit log under `run_id`.
    """
    job = owned_job(prof, transport, job_id)
    if not job:
        raise SubmitError("not_cancellable", "job %s is not one of your queued or running jobs" % job_id,
                          "it may have finished already, or it belongs to someone else")
    out = writer.cancel(job_id)
    audit(log or audit_path(prof), {"event": "cancelled", "job_id": str(job_id), "run_id": run_id,
                                    "job_name": job["name"], "user": prof["ssh"]["user"],
                                    "state_was": job["state"]})
    return {"ok": True, "job_id": str(job_id), "was": job["state"], "message": out or "cancelled"}


def rerun_spec(prof, transport, run_id):
    """What a past run was asked to do, from the plain.json its submit wrote.

    Runs submitted before this file existed, or by `launch.py run --submit`, do not have one. That is
    reported as such: rebuilding parameters by reading the rendered shell lines back out of
    job.sbatch would be guesswork, and a form filled with a guess is worse than an empty one.
    """
    d = api._run_dir(prof, run_id)
    r = transport.run("bash -s", stdin='cat %s/plain.json 2>/dev/null || echo "NO_SPEC"\n' % shlex.quote(d))
    if r.returncode != 0:
        raise api.ApiError("cluster_unreachable", "could not read the run: %s"
                           % (r.stderr or r.stdout).strip()[:200])
    if r.stdout.startswith("NO_SPEC"):
        return {"run_id": run_id, "found": False,
                "message": "this run has no plain.json, so its parameters were not recorded",
                "hint": "runs submitted from the console carry one; older runs and `launch.py run --submit` do not"}
    try:
        spec = json.loads(r.stdout)
    except ValueError:
        return {"run_id": run_id, "found": False, "message": "this run's plain.json is not readable JSON"}
    # The uploaded inputs now live in the OLD run's inputs/, and that is where a re-run should read
    # them from: re-uploading from this machine would need the local file to still be there.
    for u in spec.get("uploads") or []:
        if u.get("param") and u.get("remote"):
            spec.setdefault("params", {})[u["param"]] = u["remote"]
    return {"run_id": run_id, "found": True, "tool": spec.get("tool"), "params": spec.get("params") or {},
            "overrides": spec.get("overrides") or {}}


def submit_chain(tokens, store, prof, writer, confirm=False, log=None):
    """Submit every stage of a chain, each waiting for the stage it follows.

    Order matters and cannot be avoided: a job id only exists once that job has been submitted, so
    stage 2 cannot be queued before stage 1. That has a consequence worth being honest about, and
    the result says so in words: if stage 3 is refused by sbatch, stages 1 and 2 are already queued.
    They are listed under `queued` with their job ids, so they can be cancelled from the Runs tab.

    Every stage still goes through `submit()`, so each one is the plan that was reviewed, re-rendered
    and hash-checked. This function adds the dependency and the order, nothing else.
    """
    tokens = list(tokens or [])
    if not tokens:
        raise SubmitError("no_such_plan", "a chain needs at least one planned stage")
    recs = []
    for t in tokens:
        rec = store.get(t)
        if not rec:
            raise SubmitError("no_such_plan", "one of the stages is not known to this server any more",
                              "plans live in memory; check the cluster again and review the new chain")
        recs.append(rec)
    # Refuse the whole chain before queueing any of it: a chain half-submitted because stage 3 had a
    # failing check is the worst of both outcomes.
    bad = [i for i, r in enumerate(recs) if not r["ok"]]
    if bad:
        raise SubmitError("plan_failed_checks", "stage %s has a failing check, so nothing was submitted"
                          % ", ".join(str(i + 1) for i in bad),
                          "fix what the check reported, then check the cluster again")
    if any(r["confirm_required"] for r in recs) and not confirm:
        raise SubmitError("confirmation_required", "this chain needs an explicit confirmation",
                          "something in it affects other people on the partition")

    results, job_of, queued = [], {}, []
    for i, (token, rec) in enumerate(zip(tokens, recs)):
        after = rec.get("after")
        dep = None
        if after is not None:
            # One stage kind has SEVERAL parents: the AND-gate waits for one predictor per target.
            # SLURM takes them as afterok:A:B, meaning both must succeed, which is exactly the
            # semantics wanted: a gate that ran after one side failed would rank one target and
            # call it a weakest link.
            parents = list(after) if isinstance(after, (list, tuple)) else [after]
            ids = [job_of.get(a) for a in parents]
            missing = [a for a, j in zip(parents, ids) if not j]
            if missing:
                raise SubmitError("chain_broken",
                                  "stage %d waits for stage%s %s, which %s no job id"
                                  % (i + 1, "s" if len(missing) > 1 else "",
                                     ", ".join(str(a + 1) for a in missing),
                                     "have" if len(missing) > 1 else "has"),
                                  "stages must be submitted in order, and %d of them are already "
                                  "queued" % len(queued))
            dep = ":".join(str(j) for j in ids)
        try:
            res = submit(token, store, prof, writer, confirm=confirm, log=log, dependency=dep)
        except SubmitError as exc:
            exc.hint = ("%s. %s" % (exc.hint, _left_queued(queued))) if exc.hint else _left_queued(queued)
            raise
        res["stage"] = i
        res["after"] = after
        res["dependency"] = dep
        job_of[i] = res.get("job_id")
        results.append(res)
        if res.get("job_id"):
            queued.append({"stage": i + 1, "tool": rec["tool"], "job_id": res["job_id"],
                           "run_id": rec["run_id"]})
    return {"ok": True, "submitted": True, "stages": results, "queued": queued,
            "message": "queued %d stages: %s" % (len(queued),
                                                 ", ".join("%s (%s)" % (q["tool"], q["job_id"])
                                                           for q in queued))}


def _left_queued(queued):
    if not queued:
        return "nothing was queued"
    return ("%d earlier stage(s) are already queued: %s. Cancel them from the Runs tab if you do not "
            "want them to run." % (len(queued), ", ".join("%s %s" % (q["tool"], q["job_id"])
                                                          for q in queued)))

"""Backend for THIS repository (pipeline_plain): ProteinMPNN / AF3 / AlphaFast / ESMFold2 through `launch.py run`, scoring as a CPU sbatch.

Everything cluster-specific lives here, so the rest of the package is copyable. Safe by default: without submit=True every submit_* only
prints what it would run (launch.py's own dry run) and returns a {"dry": True} ticket, which makes the engine keep its state unchanged.

A predict ticket may chain two jobs (a CPU job that embeds a cached target MSA into the input JSONs, then the predictor); the chaining
happens lazily inside poll(), which is why poll() may update the ticket in place (the engine stores the same dict in its state file).
"""
import base64
import csv
import io
import os
import re
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path

from .base import Backend, PENDING, RUNNING, COMPLETED, FAILED

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from plain import core  # noqa: E402

_STATE = {"COMPLETED": COMPLETED, "PENDING": PENDING, "RUNNING": RUNNING, "COMPLETING": RUNNING, "CONFIGURING": PENDING, "SUSPENDED": PENDING,
          "REQUEUED": PENDING}
_TOOL = {"af3": "af3", "alphafast": "alphafast", "esmfold2": "esmfold2"}


class PlainBackend(Backend):
    def __init__(self, submit=False, profile=None, verbose=False):
        self.dry_run = not submit
        self.prof = core.load_profile(profile)
        self.verbose = verbose
        self.base = self.prof["runs"]["base_dir"]
        self.repo = self.prof["ssh"]["remote_repo_dir"]

    # ------------------------------------------------------------------ plumbing
    def _launch(self, args, submit):
        env = dict(os.environ, MSYS_NO_PATHCONV="1")
        r = subprocess.run([sys.executable, str(ROOT / "launch.py")] + args + (["--submit"] if submit else []), capture_output=True, text=True, env=env,
                           cwd=str(ROOT))
        out = r.stdout + r.stderr
        if submit:
            m = re.search(r"Submitted batch job (\d+)", out)
            if r.returncode or not m:
                raise RuntimeError("launch.py failed: %s" % out[-400:])
            return int(m.group(1)), out
        if r.returncode:
            raise RuntimeError("launch.py dry run failed: %s" % out[-400:])
        return None, out

    def _dry(self, args):
        _, out = self._launch(args, False)
        return {"dry": True, "desc": "launch.py " + " ".join(args) + (("\n" + out[:1500]) if self.verbose else "")}

    def _sh(self, cmd, stdin=None):
        return core.ssh(self.prof, cmd, stdin=stdin)

    def _stage(self, kind, label):
        """Where a generated sbatch is written. NOT /tmp: on a shared login node two users running the same
        config would collide there, and the second would submit the first one's file."""
        return "%s/_%s_%s.sbatch" % (self.base, kind, label)

    def _submit_sbatch(self, path, text):
        p = shlex.quote(path)
        r = self._sh("mkdir -p %s && cat > %s && sbatch %s" % (shlex.quote(self.base), p, p), stdin=text)
        m = re.findall(r"(\d+)\s*$", r.stdout.strip())
        if r.returncode or not m:
            raise RuntimeError("submit of %s failed: %s" % (path, (r.stderr or r.stdout)[:300]))
        return int(m[-1])

    def _resolve(self, tool, label):
        r = self._sh("ls -d %s/*_%s_%s 2>/dev/null | tail -1"
                     % (shlex.quote(self.base), tool, label)).stdout.strip()
        if not r:
            raise RuntimeError("run directory for %s/%s not found under %s" % (tool, label, self.base))
        return r

    def _state_of(self, job):
        out = self._sh("sacct -X -n -P -j %d -o State" % job).stdout.split()
        if not out:
            return PENDING                                           # not in the accounting database yet
        s = out[0].split("+")[0]
        return _STATE.get(s, FAILED)

    def _push_tree(self, local, remote):
        """One tar stream, file count verified, before anything is submitted (a truncated multi-scp once looked like a tool bug)."""
        n = sum(len(f) for _, _, f in os.walk(local))
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            t.add(local, arcname=".")
        rq = shlex.quote(remote)          # this line runs `rm -rf`: never interpolate the label raw
        r = self._sh("rm -rf %s && mkdir -p %s && cd %s && base64 -d | tar xzf -" % (rq, rq, rq), stdin=base64.b64encode(buf.getvalue()).decode())
        c = int((self._sh("find %s -type f | wc -l" % rq).stdout.strip() or 0))
        if r.returncode or c != n:
            raise RuntimeError("upload to %s failed: local %d files, remote %d. %s" % (remote, n, c, r.stderr[:200]))
        return n

    # ------------------------------------------------------------------ design
    def submit_design(self, spec):
        args = ["run", "mpnn", "-p", "pdb=" + spec["pdb"], "-p", "chains=" + spec["chain"], "-p", "fixed_positions_jsonl=" + spec["fixed_json"],
                "-p", "num_seqs=%d" % spec["num_seqs"], "-p", "temp=%s" % spec["temp"], "-p", "seed=%d" % spec["seed"],
                "-p", "backbone_noise=%s" % spec["backbone_noise"], "-p", "soluble=%s" % str(bool(spec["soluble"])).lower(),
                "--cpu", "--time", "01:00:00", "--label", spec["label"]]
        if self.dry_run:
            return self._dry(args)
        job, _ = self._launch(args, True)
        return {"job": job, "tool": "mpnn", "label": spec["label"], "stem": spec["stem"], "run_dir": self._resolve("mpnn", spec["label"])}

    def fetch_design(self, ticket):
        r = self._sh("cat %s/out/seqs/*.fa" % ticket["run_dir"])
        if r.returncode:
            raise RuntimeError("no ProteinMPNN output in %s: %s" % (ticket["run_dir"], r.stderr[:200]))
        return r.stdout

    # ------------------------------------------------------------------ predict
    def submit_predict(self, spec):
        tool = _TOOL[spec["predictor"]]
        msa = [t for t in spec["targets"] if t.get("msa_data_json")]
        pargs = ["-p", "num_samples=%d" % spec["num_samples"], "--gres", "gpu:1", "--time", "12:00:00", "--label", spec["label"]]
        if tool == "esmfold2":
            pargs = ["-p", "designed_chains=%s" % ",".join(c for c in spec.get("binder_chain", "D")), "--gres", "gpu:1", "--time", "06:00:00", "--label", spec["label"]]
        elif msa:
            pargs = ["-p", "no_msa=true"] + pargs
        remote = "%s/optimization_runs/%s" % (self.repo, spec["label"])
        if self.dry_run:
            return self._dry(["run", tool, "-p", "inputs=" + remote] + pargs)
        self._push_tree(spec["inputs_dir"], remote)
        ticket = {"tool": tool, "label": spec["label"], "remote": remote, "pargs": pargs, "job": None, "embed": None}
        if msa and tool != "esmfold2":
            ticket["embed"] = self._submit_embed(remote, msa, spec["label"])
        else:
            self._submit_predictor(ticket)
        return ticket

    def _submit_embed(self, remote, targets, label):
        """CPU job: put each target's cached MSA (an AF3 *_data.json from a data-pipeline run) into every input JSON of that target."""
        # Ship the helper the same way submit_score ships score_models.py: from this checkout into the
        # user's own repo dir.
        helper = "%s/optimization/af3_msa_cache.py" % self.repo
        src = (ROOT / "scripts" / "af3_msa_cache.py").read_text(encoding="utf-8").replace("\r\n", "\n")
        self._sh("mkdir -p %s/optimization && cat > %s" % (shlex.quote(self.repo), shlex.quote(helper)), stdin=src)
        lines = []
        for t in targets:
            # every entity with a real sequence (>= 30 aa) is looked up by sequence in the data json; short peptides keep the empty MSA.
            # (pmhc: HLA heavy chain and b2m both have MSAs in the seed run; before this loop only entities[0] was embedded.)
            for k, ent in enumerate(t["entities"]):
                seq = ent["sequence"]
                if k > 0 and len(seq) < 30:
                    continue
                lines.append("echo %s > %s/_seq_%s_%d.txt" % (shlex.quote(seq), remote, t["name"], k))
                lines.append("python3 %s embed --data-json %s --target-seq-file %s/_seq_%s_%d.txt --inputs %s | head -1"
                             % (helper, shlex.quote(t["msa_data_json"]), remote, t["name"], k, remote))
        sb = ("#!/bin/bash\n#SBATCH --job-name=plain_optembed\n#SBATCH --partition=common\n#SBATCH --mem=16G\n#SBATCH --cpus-per-task=2\n#SBATCH --time=01:00:00\n"
              "#SBATCH --output=%s/_optembed_%%j.log\nset -e -o pipefail\n%s\necho EMBED_DONE\n" % (self.base, "\n".join(lines)))
        return self._submit_sbatch(self._stage("optembed", label), sb)

    def _submit_predictor(self, ticket):
        job, _ = self._launch(["run", ticket["tool"], "-p", "inputs=" + ticket["remote"]] + ticket["pargs"], True)
        ticket["job"] = job
        ticket["run_dir"] = self._resolve(ticket["tool"], ticket["label"])

    # ------------------------------------------------------------------ score
    def submit_score(self, spec):
        script = (Path(__file__).resolve().parents[1] / "score_models.py").read_text(encoding="utf-8").replace("\r\n", "\n")
        roots = " ".join("--root %s/out" % t["run_dir"] for t in spec["predict_tickets"])
        tg = " ".join("%s:%s" % (n, ",".join(c)) for n, c in spec["targets"].items())
        csv_path = "%s/_optscore_%s.csv" % (self.base, spec["label"])
        cmd = "python3 %s/optimization/score_models.py %s --binder %s --targets %s --predictor %s --out %s" % (
            self.repo, roots, spec["binder_chain"], tg, spec["predictor"], csv_path)
        if self.dry_run:
            return {"dry": True, "desc": "score job (CPU, common): " + cmd}
        self._sh("mkdir -p %s/optimization && cat > %s/optimization/score_models.py"
                 % (shlex.quote(self.repo), shlex.quote(self.repo)), stdin=script)
        sb = ("#!/bin/bash\n#SBATCH --job-name=plain_optscore\n#SBATCH --partition=common\n#SBATCH --mem=8G\n#SBATCH --cpus-per-task=2\n#SBATCH --time=01:00:00\n"
              "#SBATCH --output=%s/_optscore_%%j.log\nrm -f %s\n%s\necho SCORE_DONE\n" % (self.base, csv_path, cmd))
        return {"job": self._submit_sbatch(self._stage("optscore", spec["label"]), sb), "csv": csv_path}

    def fetch_scores(self, ticket):
        r = self._sh("cat %s" % ticket["csv"])
        if r.returncode:
            raise RuntimeError("score table %s missing: %s" % (ticket["csv"], r.stderr[:200]))
        return list(csv.DictReader(io.StringIO(r.stdout.replace("\r\n", "\n"))))

    # ------------------------------------------------------------------ status / models
    def poll(self, ticket):
        if ticket.get("dry"):
            return COMPLETED
        if ticket.get("embed") and ticket.get("job") is None:         # chained predictor: wait for the embed job, then submit it
            s = self._state_of(ticket["embed"])
            if s == COMPLETED:
                self._submit_predictor(ticket)
                return PENDING
            return s
        return self._state_of(ticket["job"])

    def fetch_model(self, predict_ticket, design_id, target, dest):
        name = "%s_%s_model.cif" % (design_id, target)
        r = self._sh("f=$(find %s/out -name %s | head -1); [ -n \"$f\" ] && cat \"$f\""
                     % (shlex.quote(predict_ticket["run_dir"]), shlex.quote(name)))
        if r.returncode or not r.stdout.strip():
            return None
        path = dest + ".cif"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(r.stdout.replace("\r\n", "\n"))
        return path

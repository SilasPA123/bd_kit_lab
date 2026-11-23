"""Demo mode: the whole console, working against fixtures, with no cluster and no way to submit.

Why this exists. Building a run in this console means picking a target, choosing tools, filling in
parameters, reading the plan and looking at the rendered script. All of that is worth getting wrong a
few times before anything is queued, and until now every page that shows cluster state needed a live
ssh connection: no key, no VPN, or a login node having a bad day, and the console could not even be
looked at. Demo mode replaces ONE object, the transport, so every read path runs its real code
against canned answers.

What is real in demo mode and what is not:

- Real: the tool catalogue, the whole typed schema, validation, `/api/preview` (the sbatch script is
  rendered by `core.render_sbatch` exactly as a submit would render it), the structure viewer for a
  local file, the file picker, and the metrics parsers (the demo fetcher writes files in the real
  formats, so `metrics.collect` parses them for real).
- Fixture: everything that would have come from the cluster. Job lists, states, logs, queue load,
  node availability, the plan's cluster checks, output listings and downloaded file CONTENT.
- Impossible: submitting and cancelling. Demo mode creates no writer, so the routes that write
  refuse, and `SshTransport` is never constructed.

The one real risk of a feature like this is a fixture mistaken for the cluster: a fake RUNNING job
read as a real one, or a fake log read as evidence. So every fixture says so in its own text, the
server prints it, `/api/me` reports `demo: true`, and the page shows a banner that cannot be
dismissed. `NOTE` below is the single wording used in all of those places.

Stdlib only, like the rest of `plain/`.
"""
import json
import posixpath
import shlex
import time
from pathlib import Path

from . import structure as _structure
from .transport import Result

ROOT = Path(__file__).resolve().parents[1]

#: One wording, used by the server banner, /api/me and every refusal, so they cannot drift apart.
NOTE = ("DEMO MODE: no cluster is connected. Every job, log and output below is fixture data, "
        "and this console cannot submit.")

#: Paths whose health answer is deliberately not OK. These are tools that really are not installed
#: on the cluster, so the health page shows its missing and blocked states instead of a wall of green
#: that would teach the reader nothing about what the page looks like when something is wrong.
_NOT_OK = {"novelty": "MISSING", "abstab": "MISSING", "foldx": "MISSING", "evopro": "NOEXEC"}

#: tool, state, elapsed, minutes ago. Deliberately one of each state the page renders.
_RUNS = [
    ("rfd3", "COMPLETED", "00:12:41", 185),
    ("mpnn", "COMPLETED", "00:00:58", 150),
    ("alphafast", "RUNNING", "00:21:09", 22),
    ("af3", "PENDING", "00:00:00", 9),
    ("esmfold2", "FAILED", "00:01:12", 610),
    ("bindcraft", "TIMEOUT", "16:00:12", 1500),
    ("boltz", "CANCELLED", "00:00:33", 2000),
]

#: What a run of each tool leaves in `out/`, as (relative path, bytes). Shapes taken from real runs
#: so the outputs page filters (structure, sequence, metrics, log) all have something to show.
_OUT = {
    "rfd3": [("RFD_0.pdb", 141204), ("RFD_1.pdb", 139880), ("RFD_2.pdb", 142031),
             ("traj/RFD_0_traj.pdb", 2904112), ("rfd3.log", 18442)],
    "mpnn": [("seqs/RFD_0.fa", 3128), ("seqs/RFD_1.fa", 3090), ("mpnn.log", 2204)],
    # Both confidences files, with AF3's own names: the big per-token `_confidences.json` and the
    # small `_summary_confidences.json`. The names are not interchangeable, and the second one is the
    # file `metrics.collect` reads, so a fixture with only the first would demo an empty table.
    "alphafast": [("RFD_0/RFD_0_seq1/RFD_0_seq1_model.cif", 388112),
                  ("RFD_0/RFD_0_seq1/RFD_0_seq1_confidences.json", 418880),
                  ("RFD_0/RFD_0_seq1/RFD_0_seq1_summary_confidences.json", 1104),
                  ("RFD_0/RFD_0_seq1/ranking_scores.csv", 212),
                  ("RFD_0/RFD_0_seq2/RFD_0_seq2_model.cif", 389004),
                  ("RFD_0/RFD_0_seq2/RFD_0_seq2_confidences.json", 419902),
                  ("RFD_0/RFD_0_seq2/RFD_0_seq2_summary_confidences.json", 1101),
                  ("alphafast.log", 9110)],
    "af3": [("RFD_0/RFD_0_seq1/RFD_0_seq1_model.cif", 388440),
            ("RFD_0/RFD_0_seq1/RFD_0_seq1_confidences.json", 415512),
            ("RFD_0/RFD_0_seq1/RFD_0_seq1_summary_confidences.json", 1098),
            ("af3.log", 11002)],
    "esmfold2": [("esmfold2.log", 3880)],
    "bindcraft": [("Trajectory/traj_1.pdb", 1204880), ("Accepted/acc_1.pdb", 148002),
                  ("bindcraft.log", 220114)],
    "boltz": [("boltz.log", 1002)],
}

#: Parameters each fixture run was "submitted" with, so the re-run button fills a real form.
_PARAMS = {
    "rfd3": {"pdb": "/demo/inputs/target.pdb", "contigs": "[A1-187/0 60-90]",
             "hotspots": "[A156,A160]", "num_designs": "8"},
    "mpnn": {"pdb": "/demo/rfd3/out/RFD_0.pdb", "chains": "A", "num_seqs": "4", "fixed_mode": "none"},
    "alphafast": {"json_dir": "/demo/inputs/af3_in"},
    "af3": {"json_dir": "/demo/inputs/af3_in"},
    "esmfold2": {"json_dir": "/demo/inputs/af3_in"},
    "bindcraft": {"settings": "/demo/inputs/bc.json"},
    "boltz": {"input": "/demo/inputs/boltz.yaml"},
}

_LOGS = {
    "COMPLETED": "loading weights\nstep 1/8 done\nstep 8/8 done\nwrote 3 files to out/\nelapsed 12m41s\n",
    "RUNNING": "loading weights\npredicting RFD_0_seq1 ... done (ipTM 0.78)\npredicting RFD_0_seq2 ...\n",
    "PENDING": None,                                     # a pending job has no log yet: NO_LOG
    "FAILED": "Traceback (most recent call last):\n  File \"fold.py\", line 88\n"
              "RuntimeError: CUDA out of memory\n",
    "TIMEOUT": "trajectory 6/40 accepted\ntrajectory 7/40 ...\n"
               "slurmstepd: JOB CANCELLED DUE TO TIME LIMIT\n",
    "CANCELLED": "loading weights\nslurmstepd: JOB CANCELLED BY USER\n",
}

_BLOCKING = ("NOACCESS", "NOEXEC", "NOREAD", "NOWRITE")


#: What the placeholders in `site_profile.json` become when there is no real profile yet. Visibly not
#: a real NetID: the demo's paths are shown all over the page, and `spa29` on somebody else's screen
#: would be a small lie about whose cluster account this is.
DEMO_USER = "demo_user"

#: And the same for the owner of a path the demo pretends is closed. The advice sentence it lands in
#: reads "ask <owner>, who owns <path>, to let your account in (`chmod 711`)", the path in it is real,
#: and somebody read that as a real errand and went looking for the account. A fabricated name has to
#: say it is fabricated inside the one sentence it appears in, because that sentence travels alone.
#: It has to stay username-shaped: `api.health` sanitises the owner it parses down to a username
#: charset (an owner name is about to be shown as "ask this person"), so a parenthetical is stripped
#: and "demo_owner (not a real account)" would arrive as "demo_ownernotarealaccount".
DEMO_OWNER = "demo_owner_not_a_real_account"


def profile(path=None, cluster=None, site=None):
    """The profile a demo runs on, so a fresh clone can open the console before any setup.

    Order: an explicit `--profile` wins; then this machine's own `cluster_profile.json`, so the demo
    shows the paths and partition somebody will really be using; and failing that the shared
    `site_profile.json` with its `__NETID__` and `__WORKDIR__` placeholders filled in. The last case
    is the one that matters: `cluster_profile.json` is written by setup, so until then the console
    could not start at all, which is exactly when a person most wants to look at it.
    """
    from . import core
    if path:
        return core.load_profile(path)
    cluster = Path(cluster) if cluster else ROOT / "cluster_profile.json"
    if cluster.is_file():
        return json.loads(cluster.read_text())
    site = Path(site) if site else ROOT / "site_profile.json"
    text = site.read_text().replace("__NETID__", DEMO_USER) \
                          .replace("__WORKDIR__", "/hpc/group/dhvi/AzoiteiLab/" + DEMO_USER)
    return json.loads(text)


def _ts(mins_ago, fmt="%Y-%m-%dT%H:%M:%S"):
    return time.strftime(fmt, time.localtime(time.time() - mins_ago * 60))


def fixture_runs(prof):
    """The fixture job list, keyed by run id. Times are relative to now, so the demo never looks like
    a snapshot from months ago, and the ids are valid `api.RUN_ID_RE` run ids."""
    base = prof["runs"]["base_dir"].rstrip("/")
    out = {}
    for i, (tool, state, elapsed, ago) in enumerate(_RUNS):
        run_id = "%s_%s" % (_ts(ago, "%Y%m%d_%H%M%S"), tool)
        out[run_id] = {"run_id": run_id, "job_id": str(62171000 + i * 37), "tool": tool,
                       "state": state, "elapsed": elapsed, "ago": ago,
                       "run_dir": "%s/%s" % (base, run_id),
                       "partition": "common" if tool == "mpnn" else prof["slurm"]["partition"]}
    return out


class DemoTransport(object):
    """Answers the read paths' commands from fixtures. Has no network of any kind.

    Dispatch is on the shape of the command, or of the script sent on stdin, because that is what the
    callers actually send: `sacct`, `squeue` and `sinfo` as commands, and everything else as a bash
    script through `bash -s`. An unrecognised command returns empty output with status 0, which is
    what a caller gets from a cluster where nothing matched, rather than a crash.
    """

    def __init__(self, prof):
        self.prof = prof
        self.runs = fixture_runs(prof)
        self.calls = []

    # ---------------------------------------------------------- helpers
    def _by_dir(self, text):
        """The fixture run whose directory this script mentions, or None."""
        for run in self.runs.values():
            if run["run_dir"] in text:
                return run
        return None

    def _health(self, script):
        lines = []
        for line in script.splitlines():
            if not line.startswith("chk "):
                continue
            parts = shlex.split(line)
            if len(parts) < 3:
                continue
            path = parts[2]
            verdict = "OK"
            for needle, bad in _NOT_OK.items():
                if needle in path:
                    verdict = bad
                    break
            lines.append("%s|%s" % (verdict, path))
            if verdict in _BLOCKING:
                lines.append("WHO|%s|%s|%s" % (path, posixpath.dirname(path), DEMO_OWNER))
        return "\n".join(lines) + "\n"

    def _sacct(self):
        base = self.prof["runs"]["base_dir"].rstrip("/")
        home = posixpath.dirname(base)
        rows = []
        for run in sorted(self.runs.values(), key=lambda x: -x["ago"]):
            ended = "Unknown" if run["state"] in ("RUNNING", "PENDING") else _ts(max(0, run["ago"] - 12))
            rows.append("|".join([run["job_id"], "plain_" + run["tool"], run["state"], run["elapsed"],
                                  _ts(run["ago"]), ended, run["partition"], run["run_dir"],
                                  _ts(run["ago"] + 1)]))
        # Two rows that are NOT runs of this toolbox, because the job list shows them on purpose: an
        # install job (plain_*, but its workdir is elsewhere) and a campaign of one's own.
        rows.append("|".join(["62160004", "plain_create_rfd4_env", "COMPLETED", "00:27:18", _ts(2600),
                              _ts(2573), self.prof["slurm"]["partition"], home + "/maintenance",
                              _ts(2601)]))
        rows.append("|".join(["62150002", "bc1_bulk29", "RUNNING", "09:14:02", _ts(555), "Unknown",
                              self.prof["slurm"]["partition"], home + "/bindcraft", _ts(556)]))
        return "\n".join(rows) + "\n"

    def _squeue_partition(self):
        me = self.prof["ssh"]["user"]
        rows = [(me, "RUNNING"), (me, "RUNNING"), (me, "PENDING"),
                ("ab123", "RUNNING"), ("ab123", "RUNNING"), ("ab123", "PENDING"),
                ("cd456", "RUNNING"), ("cd456", "PENDING"), ("cd456", "PENDING")]
        return "\n".join("%s|%s" % (u, s) for u, s in rows) + "\n"

    def _squeue_job(self, cmd):
        """`squeue -h -j <id> -u <user>`: a row only for a fixture job that is still queued."""
        want = [t for t in cmd.split() if t.isdigit()]
        for run in self.runs.values():
            if run["job_id"] in want and run["state"] in ("RUNNING", "PENDING"):
                return "%s|%s|plain_%s|%s\n" % (run["job_id"], run["state"], run["tool"],
                                                run["partition"])
        return ""

    def _plan_checks(self, script):
        """The tagged lines `plan.checks_script` asks for: P (paths), SPACE, MINE, NODE."""
        lines = []
        for line in script.splitlines():
            if line.startswith("p_info "):
                path = shlex.split(line)[1]
                base = (self.prof.get("runs") or {}).get("base_dir", "").rstrip("/")
                if self._by_dir(path) is not None:
                    lines.append("P|%s|dir|7" % path)
                elif base and path.startswith(base + "/"):
                    # Under the runs directory but not one of the fixture runs, so it does not exist
                    # yet: it is the directory this plan would create, or the input an earlier stage
                    # of a chain writes. Reporting an empty directory would hide both of those
                    # messages, and those messages are most of what a plan is for.
                    lines.append("P|%s|missing|0" % path)
                elif not posixpath.splitext(path)[1]:
                    lines.append("P|%s|dir|0" % path)
                else:
                    lines.append("P|%s|file|%d" % (path, 141204))
            elif line.startswith("df -Pk"):
                mount = shlex.split(line.split("2>")[0])[2]
                lines.append("SPACE|%d|%s" % (812 * 1048576, mount))        # 812 GB free
        for run in self.runs.values():
            if run["state"] in ("RUNNING", "PENDING"):
                lines.append("MINE|%s|%s|gpu:a6000:1|12:00:00|%s"
                             % (run["job_id"], run["state"], run["partition"]))
        lines += ["NODE|gpu:a6000:4(S:0-1)|gpu:a6000:3(IDX:0-2)|mixed",
                  "NODE|gpu:a5000:8(S:0-1)|gpu:a5000:8(IDX:0-7)|mixed",
                  "NODE|gpu:5000_ada:2(S:0-1)|gpu:5000_ada:0(IDX:N/A)|idle"]
        return "\n".join(lines) + "\n"

    def _log(self, script):
        run = self._by_dir(script)
        if run is None:
            return "NO_LOG\n"
        body = _LOGS.get(run["state"])
        if body is None:
            return "NO_LOG\n"
        return "[%s]\n%s" % (NOTE, body)

    def _script(self, script):
        run = self._by_dir(script)
        if run is None:
            return "NO_SCRIPT\n"
        sl = self.prof["slurm"]
        return ("#!/bin/bash\n"
                "# %s\n"
                "#SBATCH --job-name=plain_%s\n"
                "#SBATCH --partition=%s\n"
                "#SBATCH --gres=%s\n"
                "#SBATCH --mem=%s\n"
                "#SBATCH --time=%s\n"
                "#SBATCH --output=%s/slurm_%%j.log\n"
                "\n"
                "# A real job.sbatch is rendered by core.render_sbatch. To see that renderer in demo\n"
                "# mode, build a run and press Preview: the preview is the real thing, not a fixture.\n"
                "echo demo\n") % (NOTE, run["tool"], run["partition"], sl.get("gres", ""),
                                  sl.get("mem", ""), sl.get("time", ""), run["run_dir"])

    def _listing(self, script):
        run = self._by_dir(script)
        if run is None or run["state"] == "PENDING":
            return "NODIR\n"
        files = _OUT.get(run["tool"], [])
        out_dir = run["run_dir"] + "/out"
        when = time.time() - run["ago"] * 60
        lines = ["F|%d|%.1f|%s/%s" % (b, when, out_dir, rel) for rel, b in files]
        lines.append("N|%d" % len(files))
        return "\n".join(lines) + "\n"

    def _spec(self, script):
        run = self._by_dir(script)
        if run is None:
            return "NO_SPEC\n"
        return json.dumps({"run_id": run["run_id"], "tool": run["tool"],
                           "params": _PARAMS.get(run["tool"], {}), "overrides": {},
                           "user": self.prof["ssh"]["user"], "uploads": [], "demo": True},
                          indent=1, sort_keys=True) + "\n"

    def _structure(self, script):
        """A remote structure read. Served only for a path inside a fixture run, and the content is
        the kit's own `tests/tiny.pdb`, which is a real (tiny) structure: inventing coordinates would
        put a protein that does not exist in front of someone who is looking at a structure."""
        if self._by_dir(script) is None:
            # The caller's own sentinel, taken from the module that defines it rather than retyped:
            # a different string here would come back as "no atoms in this file", which reads as a
            # broken structure instead of a missing one. A test pins the 404 that proves it.
            return _structure._NO_FILE + "\n"
        return "REMARK   1 %s\n%s" % (NOTE, _tiny())

    # ------------------------------------- the one method a transport has
    def run(self, cmd, stdin=None):
        self.calls.append((cmd, stdin))
        s = stdin or ""
        if cmd.startswith("sacct"):
            return Result(0, self._sacct(), "")
        if cmd.startswith("squeue -p"):
            return Result(0, self._squeue_partition(), "")
        if cmd.startswith("squeue"):
            return Result(0, self._squeue_job(cmd), "")
        if cmd.startswith("sinfo"):
            return Result(0, "", "")
        if "chk()" in s:
            return Result(0, self._health(s), "")
        if "p_info()" in s:
            return Result(0, self._plan_checks(s), "")
        if "slurm_*.log" in s:
            return Result(0, self._log(s), "")
        if "job.sbatch" in s:
            return Result(0, self._script(s), "")
        if "plain.json" in s:
            return Result(0, self._spec(s), "")
        if "-printf" in s:
            return Result(0, self._listing(s), "")
        if "wc -c <" in s:
            return Result(0, self._structure(s), "")
        return Result(0, "", "")


def _tiny():
    """The kit's own tiny structure, used wherever demo mode has to hand back a structure."""
    p = ROOT / "tests" / "tiny.pdb"
    return p.read_text() if p.is_file() else ""


class DemoFetcher(object):
    """A download, in demo mode, writes a file in the REAL format of what it claims to be.

    That is deliberate: the metrics view parses what has been downloaded, with the same parsers it
    uses on real output, so a placeholder would only ever demo an empty table. The numbers are made
    up and every file says so on its first line, which each format keeps as a comment or a name.
    """

    def get(self, remote, local):
        p = Path(local)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(fixture_file(posixpath.basename(remote)), encoding="utf-8")


def fixture_file(name):
    low = name.lower()
    if low.endswith((".fa", ".fasta")):
        # ProteinMPNN's own format, global_score header included: that header is what the AF3 input
        # builder requires, so a demo without it would not exercise `plain/inputs.py` at all.
        return (">demo, score=1.4210, global_score=1.4210, seed=0, DEMO FIXTURE\n"
                "SPEELKAKLEEWLKAEKVSEEELRKFMEEYARMVEEHKKLFEEFLKA\n"
                ">demo, T=0.1, sample=1, score=1.1902, global_score=1.3088, seq_recovery=0.3404, DEMO FIXTURE\n"
                "SPEEVKAKLEEWLKAEKVSEEELRKFLEEYARLVEEHKKLFEEFLKA\n")
    if low.endswith("_summary_confidences.json"):
        # The shape `metrics.af3_rows` reads. Checked before the per-token file below, because
        # `_summary_confidences.json` also ends with `_confidences.json`.
        return json.dumps({"iptm": 0.78, "ptm": 0.81, "ranking_score": 0.79,
                           "fraction_disordered": 0.12, "has_clash": 0.0,
                           "chain_iptm": [0.78, 0.76], "chain_ptm": [0.88, 0.80],
                           "demo": True, "note": NOTE}, indent=1) + "\n"
    if low.endswith("_confidences.json"):
        # AF3's big per-token file. Short here, and the same keys, so anything reading it finds the
        # arrays it expects rather than a summary under the wrong name.
        return json.dumps({"atom_plddts": [78.4, 81.2, 79.9], "pae": [[0.5, 3.1], [3.0, 0.5]],
                           "token_chain_ids": ["A", "B"], "demo": True, "note": NOTE}, indent=1) + "\n"
    if low.endswith(".csv"):
        return "# %s\nmodel,ranking_score\n0,0.79\n1,0.74\n" % NOTE
    if low.endswith(".json"):
        return json.dumps({"demo": True, "note": NOTE}, indent=1) + "\n"
    if low.endswith((".pdb", ".cif", ".mmcif", ".ent")):
        return "REMARK   1 %s\n%s" % (NOTE, _tiny())
    return "%s\n" % NOTE


def staging_dir():
    """Where the file picker stages in demo mode: its own directory, never the real `uploads/`, so a
    demo session cannot leave files among the ones a real run was built from."""
    return ROOT / "uploads" / "demo"


def outputs_dir():
    """Where a demo download lands, for the same reason: a fixture file named after today's date and
    a real tool, sitting among real downloads, is the kind of thing nobody untangles later."""
    return ROOT / "outputs" / "demo"

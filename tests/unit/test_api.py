"""Unit tests for plain.api and plain.transport. No cluster, no ssh: FakeTransport only.

    python -m unittest discover -s tests/unit -v
"""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import api                                                    # noqa: E402
from plain.transport import FakeTransport, ReadOnlyTransport             # noqa: E402

PROF = {
    "ssh": {"user": "tester", "host": "h", "remote_repo_dir": "/g/tester/PipelinePlain"},
    "runs": {"base_dir": "/g/tester/plain_runs", "scratch_dir": "/cwork/tester/s", "local_bin_dir": "/g/tester/bin"},
    "slurm": {"partition": "dhvi-gpu"},
    "tools": {
        "mpnn": {"install_path": "/lab/ProteinMPNN"},
        "rfd4": {"venv_path": "/g/spa/rfd4/.venv", "hf_home": "/g/spa/hf", "af3_image": None,
                 "commit": "abc", "_note": "/not/a/path"},
        "boltz": {"venv_path": "/g/spa/boltz_venv"},
    },
}

SACCT = "\n".join([
    "100|plain_mpnn|COMPLETED|00:01:02|2026-11-09T10:00:00|2026-11-09T10:01:02|common|/g/tester/plain_runs/20261109_100000_mpnn|2026-11-09T10:00:00",
    "101|plain_rfd4|RUNNING|00:10:00|2026-11-10T09:00:00|Unknown|dhvi-gpu|/g/tester/plain_runs/20261110_090000_rfd4_arm1|2026-11-10T09:00:00",
    "102|bdark_x|RUNNING|01:00:00|2026-11-10T08:00:00|Unknown|dhvi-gpu|/g/tester/bdark_runs/x|2026-11-10T07:59:00",
    "103|plain_af3|PENDING|00:00:00|Unknown|Unknown|dhvi-gpu|/g/tester/plain_runs/20261110_120000_af3|2026-11-10T12:00:00",
    "104|plain_boltz|CANCELLED by 5|00:00:05|2026-11-08T10:00:00|2026-11-08T10:00:05|dhvi-gpu|/g/tester/plain_runs/20261108_100000_boltz|2026-11-08T10:00:00",
    "105|plain_rfaa_env|RUNNING|00:05:00|2026-11-10T13:00:00|Unknown|dhvi-gpu|/home/tester|2026-11-10T12:59:00",
])


class CatalogTests(unittest.TestCase):
    def test_wired_and_blocked(self):
        cat = {t["name"]: t for t in api.tool_catalog()}
        self.assertTrue(cat["rfd4"]["wired"])
        self.assertTrue(cat["rfd3"]["wired"])
        blocked = [t for t in cat.values() if not t["wired"] and t["blocked"]]
        self.assertTrue(blocked, "expected at least one blocked tool with a reason")
        json.dumps(list(cat.values()))                   # must be JSON-ready

    def test_driver_is_wired_without_an_adapter(self):
        cat = {t["name"]: t for t in api.tool_catalog()}
        om = cat["optimize_mpnn"]
        self.assertTrue(om["wired"] and om["driver"])
        self.assertNotIn("optimize_mpnn", api.ADAPTERS)
        self.assertEqual(om["needs"], ["mpnn"])


class HealthTests(unittest.TestCase):
    def test_profile_paths_skip_notes_nulls_and_non_paths(self):
        paths = [p for _t, _k, _kind, p in api.profile_paths(PROF)]
        self.assertIn("/g/spa/rfd4/.venv", paths)
        self.assertNotIn("/not/a/path", paths)
        self.assertNotIn("abc", paths)
        kinds = {k: kind for _t, k, kind, _p in api.profile_paths(PROF)}
        self.assertEqual(kinds["venv_path"], "interp")
        self.assertEqual(kinds["base_dir"], "write")

    def test_blocked_missing_ok(self):
        out = "\n".join([
            "OK|/lab/ProteinMPNN",
            "NOEXEC|/g/spa/rfd4/.venv|",              # interpreter not executable by this user
            "OK|/g/spa/hf",
            "MISSING|/g/spa/boltz_venv",
            "OK|/g/tester/plain_runs", "OK|/cwork/tester/s", "OK|/g/tester/bin", "NOWRITE|/g/tester/PipelinePlain",
        ])
        h = api.health(PROF, FakeTransport({"chk()": out}))
        self.assertEqual(h["tools"]["mpnn"]["status"], "ok")
        self.assertEqual(h["tools"]["rfd4"]["status"], "blocked")
        self.assertEqual(h["tools"]["boltz"]["status"], "missing")
        self.assertEqual(h["tools"]["rfd3"]["status"], "no_profile")      # wired but absent from this profile
        self.assertFalse(h["user_paths_ok"])

    def test_driver_status_follows_its_dependencies(self):
        prof = json.loads(json.dumps(PROF))
        prof["tools"]["af3"] = {"container_path": "/g/af3.sif"}
        base = ["OK|/g/tester/plain_runs", "OK|/cwork/tester/s", "OK|/g/tester/bin", "OK|/g/tester/PipelinePlain",
                "OK|/g/spa/rfd4/.venv", "OK|/g/spa/hf", "OK|/g/spa/boltz_venv"]
        good = api.health(prof, FakeTransport({"chk()": "\n".join(base + ["OK|/lab/ProteinMPNN", "OK|/g/af3.sif"])}))
        self.assertEqual(good["tools"]["optimize_mpnn"]["status"], "ok")
        self.assertEqual(good["tools"]["optimize_mpnn"]["problems"], [])
        no_mpnn = api.health(prof, FakeTransport({"chk()": "\n".join(base + ["MISSING|/lab/ProteinMPNN", "OK|/g/af3.sif"])}))
        self.assertEqual(no_mpnn["tools"]["optimize_mpnn"]["status"], "missing")
        self.assertIn("mpnn", [p["path"] for p in no_mpnn["tools"]["optimize_mpnn"]["problems"]])
        no_pred = api.health(prof, FakeTransport({"chk()": "\n".join(base + ["OK|/lab/ProteinMPNN", "NOEXEC|/g/af3.sif"])}))
        self.assertNotEqual(no_pred["tools"]["optimize_mpnn"]["status"], "ok")      # no usable predictor at all

    def test_no_path_is_checked_two_different_ways(self):
        """health keys its verdicts by PATH, and 13 paths in the real profile belong to two tools
        (af3 and alphafast share a model directory, boltz and mosaic a weights directory). That is
        safe only while the check KIND follows the profile key rather than the tool, so the same path
        always gets the same verdict. A new tool whose `source_bin` is another tool's `install_path`
        would break that silently, and the last line printed would decide. This is the guard."""
        for name in ("lab_profile.json", "tests/snapshots/profile_frozen.json"):
            kinds = {}
            for tool, key, kind, path in api.profile_paths(json.loads((ROOT / name).read_text())):
                self.assertEqual(kinds.setdefault(path, kind), kind,
                                 "%s: %s is checked as both %s and %s (%s/%s)"
                                 % (name, path, kinds[path], kind, tool, key))

    def test_a_closed_directory_comes_back_with_its_owner(self):
        """The `whose` lines are what turns "NOACCESS /hpc/home/xyz12/..." into "ask xyz12". They are
        extra lines in the same output, so a verdict parser that ignores them keeps working."""
        out = "\n".join([
            "OK|/lab/ProteinMPNN", "NOACCESS|/g/spa/rfd4/.venv",
            "WHO|/g/spa/rfd4/.venv|/hpc/home/xyz12|xyz12",
            "OK|/g/spa/hf", "MISSING|/g/spa/boltz_venv", "WHO|/g/spa/boltz_venv|/g/spa|spa",
            "OK|/g/tester/plain_runs", "OK|/cwork/tester/s", "OK|/g/tester/bin", "OK|/g/tester/PipelinePlain",
        ])
        h = api.health(PROF, FakeTransport({"chk()": out}))
        self.assertEqual(h["tools"]["rfd4"]["advice"]["ask"], {"user": "xyz12", "dir": "/hpc/home/xyz12"})
        self.assertIn("xyz12", h["tools"]["rfd4"]["advice"]["action"])
        # A missing path has an owner too (the deepest directory that does exist), but nobody to ask:
        # it is not a permission problem, so the action is the install, not a request to a person.
        self.assertIsNone(h["tools"]["boltz"]["advice"]["ask"])
        self.assertIsNone(h["tools"]["mpnn"]["advice"], "a working tool has nothing to advise")

    def test_an_unmapped_nfs_owner_cannot_inject_anything_into_the_page(self):
        """stat prints whatever the id maps to, and that string is about to be shown to a person."""
        out = "\n".join([
            "OK|/lab/ProteinMPNN", "NOACCESS|/g/spa/rfd4/.venv",
            "WHO|/g/spa/rfd4/.venv|/hpc/home/x|<script>alert(1)</script>",
            "OK|/g/spa/hf", "OK|/g/spa/boltz_venv",
            "OK|/g/tester/plain_runs", "OK|/cwork/tester/s", "OK|/g/tester/bin", "OK|/g/tester/PipelinePlain",
        ])
        h = api.health(PROF, FakeTransport({"chk()": out}))
        self.assertEqual(h["tools"]["rfd4"]["advice"]["ask"]["user"], "scriptalert1script")

    def test_script_is_read_only_and_valid_bash(self):
        script = api.health_script(api.profile_paths(PROF))
        ReadOnlyTransport(FakeTransport())._check(script, "script")       # must not raise
        if shutil.which("bash"):
            r = subprocess.run(["bash", "-n"], input=script.encode(), capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr.decode())

    def test_real_profile_script_is_valid_bash(self):
        prof = json.loads((ROOT / "lab_profile.json").read_text())
        script = api.health_script(api.profile_paths(prof))
        ReadOnlyTransport(FakeTransport())._check(script, "script")
        if shutil.which("bash"):
            r = subprocess.run(["bash", "-n"], input=script.encode(), capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr.decode())

    def test_a_path_the_kit_does_not_ship_is_a_problem_not_a_pass(self):
        """An empty value marks a path that lives under somebody else's directory, so the kit never
        carried it. There is nothing to send to the cluster, which is exactly why it has to be
        reported here: profile_paths skips it, so without this the tool would come back `ok` and the
        person would find out at submit time."""
        prof = json.loads(json.dumps(PROF))
        prof["tools"]["pyrosetta"] = {"env_path": "", "_note": "ask the lab"}
        out = "\n".join(["OK|/lab/ProteinMPNN", "OK|/g/spa/rfd4/.venv", "OK|/g/spa/hf", "OK|/g/spa/boltz_venv",
                          "OK|/g/tester/plain_runs", "OK|/cwork/tester/s", "OK|/g/tester/bin",
                          "OK|/g/tester/PipelinePlain"])
        h = api.health(prof, FakeTransport({"chk()": out}))
        self.assertEqual(h["tools"]["pyrosetta"]["status"], "missing")
        self.assertEqual([p["status"] for p in h["tools"]["pyrosetta"]["problems"]], ["UNSET"])
        self.assertIn("ask the lab", h["tools"]["pyrosetta"]["advice"]["action"])

    def test_a_cpu_utility_is_judged_by_your_copy_not_by_the_shared_original(self):
        """Found by a live rehearsal: health called seqkit `ok` from the readable shared original while
        the job died with "No such file or directory" on <local_bin_dir>/seqkit. The original has no
        execute bit on purpose, and `setup-bin` makes the copy, so the copy is what decides."""
        prof = json.loads(json.dumps(PROF))
        prof["tools"]["seqkit"] = {"install_path": "/lab/seqkit", "source_bin": "/lab/seqkit/seqkit"}
        base = ["OK|/lab/ProteinMPNN", "OK|/g/spa/rfd4/.venv", "OK|/g/spa/hf", "OK|/g/spa/boltz_venv",
                "OK|/g/tester/plain_runs", "OK|/cwork/tester/s", "OK|/g/tester/bin",
                "OK|/g/tester/PipelinePlain", "OK|/lab/seqkit", "OK|/lab/seqkit/seqkit"]
        out = "\n".join(base + ["MISSING|/g/tester/bin/seqkit"])
        h = api.health(prof, FakeTransport({"chk()": out}))
        self.assertEqual(h["tools"]["seqkit"]["status"], "missing")
        self.assertIn("setup-bin", h["tools"]["seqkit"]["advice"]["action"])
        ok = "\n".join(base + ["OK|/g/tester/bin/seqkit"])
        self.assertEqual(api.health(prof, FakeTransport({"chk()": ok}))["tools"]["seqkit"]["status"], "ok")

    def test_an_unset_key_sends_nothing_to_the_cluster(self):
        prof = json.loads(json.dumps(PROF))
        prof["tools"]["pyrosetta"] = {"env_path": ""}
        self.assertNotIn("chk ", "\n".join(l for l in api.health_script(api.profile_paths(prof)).splitlines()
                                            if "pyrosetta" in l))


class RunTests(unittest.TestCase):
    def test_list_runs_shows_every_job_with_its_kind(self):
        runs = api.list_runs(PROF, FakeTransport({"sacct": SACCT}))
        self.assertEqual([r["run_id"] for r in runs],       # newest submission first, Start=Unknown or not
                         ["job_105", "20261110_120000_af3", "20261110_090000_rfd4_arm1", "job_102",
                          "20261109_100000_mpnn", "20261108_100000_boltz"])
        kinds = {r["job_id"]: r["kind"] for r in runs}
        self.assertEqual(kinds, {"100": "run", "101": "run", "102": "external", "103": "run", "104": "run",
                                 "105": "maintenance"})
        self.assertEqual(len(api.list_runs(PROF, FakeTransport({"sacct": SACCT}), limit=2)), 2)
        by_job = {r["job_id"]: r for r in runs}
        self.assertEqual(by_job["101"]["tool"], "rfd4")
        self.assertEqual(by_job["102"]["tool"], "bdark_x")             # not a toolbox run, but visible and RUNNING
        self.assertEqual(by_job["102"]["state"], "RUNNING")
        self.assertEqual(by_job["104"]["state"], "CANCELLED")           # "CANCELLED by 5" reduced to the state word
        self.assertEqual(sum(r["state"] == "RUNNING" for r in runs), 3)
        # only toolbox runs have a run id that the log/script endpoints accept
        self.assertTrue(all(api.RUN_ID_RE.match(r["run_id"]) for r in runs if r["kind"] == "run"))
        self.assertFalse(any(api.RUN_ID_RE.match(r["run_id"]) for r in runs if r["kind"] != "run"))

    def test_list_runs_uses_one_call(self):
        t = FakeTransport({"sacct": SACCT})
        api.list_runs(PROF, t)
        self.assertEqual(len(t.calls), 1)

    def test_queue_overview(self):
        q = api.queue_overview(PROF, FakeTransport({"squeue": "a|RUNNING\na|RUNNING\nb|PENDING\n"}))
        self.assertEqual((q["running"], q["pending"]), (2, 1))
        self.assertEqual(q["by_user"]["a"]["RUNNING"], 2)

    def test_run_id_validation(self):
        t = FakeTransport({"": "x"})
        for bad in ("../etc", "20261110_090000_rfd4;rm -rf ~", "", None, "20261110_090000_"):
            with self.assertRaises(api.ApiError):
                api.tail_log(PROF, t, bad)
        self.assertEqual(t.calls, [])                          # nothing reached the transport
        ok = api.tail_log(PROF, FakeTransport({"": "line1\nline2\n"}), "20261110_090000_rfd4_arm1")
        self.assertTrue(ok["found"])

    def test_tail_log_missing(self):
        r = api.tail_log(PROF, FakeTransport({"slurm_": "NO_LOG\n"}), "20261110_090000_rfd4")
        self.assertFalse(r["found"])


class ReadOnlyTransportTests(unittest.TestCase):
    def setUp(self):
        self.t = ReadOnlyTransport(FakeTransport({"": "ok"}))

    def test_refuses_writes(self):
        for cmd in ("sbatch job.sbatch", "scancel 1", "rm -rf x", "bash -s > out", "cat x > y", "mkdir z"):
            with self.assertRaises(PermissionError, msg=cmd):
                self.t.run(cmd)

    def test_refuses_scripts_that_write(self):
        for script in ("sbatch x\n", "echo hi > f\n", "rm -rf /\n", "scancel 4\n"):
            with self.assertRaises(PermissionError, msg=script):
                self.t.run("bash -s", stdin=script)

    def test_allows_read_commands(self):
        self.assertEqual(self.t.run("squeue -h").stdout, "ok")
        self.assertEqual(self.t.run("bash -s", stdin='f=$(ls x 2>/dev/null); stat -c %F "$f" 2>&1\n').stdout, "ok")

    def test_api_commands_pass_the_guard(self):
        t = ReadOnlyTransport(FakeTransport({"sacct": SACCT, "squeue": "a|RUNNING\n", "": "x"}))
        api.list_runs(PROF, t)
        api.queue_overview(PROF, t)
        api.tail_log(PROF, t, "20261110_090000_rfd4")
        api.run_script(PROF, t, "20261110_090000_rfd4")
        api.health(PROF, t)


if __name__ == "__main__":
    unittest.main()

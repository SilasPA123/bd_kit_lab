"""Tests for plain/plan.py: the preflight that must never write anything.

The fixtures are the REAL output shapes read from dcc-login on 2026-11-18 (sinfo 25.11 Gres/GresUsed,
squeue %b, df -Pk), because the two bugs worth catching here are both parsing bugs: narrow sinfo -O
fields run the node name into the next column, and an invalid squeue -O field is dropped with exit
code 0. Both would have produced a confident, wrong answer.
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import api, plan                                              # noqa: E402
from plain.transport import FakeTransport, ReadOnlyTransport             # noqa: E402

PROF = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())

# One reply for the single `bash -s` round trip a plan makes.
NODES = ("NODE|gpu:5000_ada:4(S:1)|gpu:5000_ada:0(IDX:N/A)|idle\n"
         "NODE|gpu:a6000:4(S:0-1)|gpu:a6000:0(IDX:N/A)|idle\n"
         "NODE|gpu:a5000:4(S:0-1)|gpu:a5000:0(IDX:N/A)|idle\n")
SPACE = "SPACE|104857600|/hpc/group\n"                                   # 100 GB free
HEALTHY = {"tools": {"mpnn": {"status": "ok", "problems": []},
                     "rfd1": {"status": "ok", "problems": []},
                     "seqkit": {"status": "ok", "problems": []}}}


def facts(extra="", space=SPACE, nodes=NODES):
    return {"p_info": space + nodes + extra}


class DurationTests(unittest.TestCase):
    def test_slurm_duration_grammar(self):
        """A bare integer is MINUTES in Slurm. Reading it as hours would understate a limit 60-fold."""
        self.assertEqual(plan.hours("12:00:00"), 12.0)
        self.assertEqual(plan.hours("30"), 0.5)
        self.assertEqual(plan.hours("90:00"), 1.5)
        self.assertEqual(plan.hours("2-00:00:00"), 48.0)
        self.assertEqual(plan.hours("1-06"), 30.0)
        self.assertAlmostEqual(plan.hours("00:07:30"), 0.125)

    def test_unreadable_duration_is_none_not_zero(self):
        for bad in ("", None, "UNLIMITED", "later", "x:y", "1:2:3:4"):
            self.assertIsNone(plan.hours(bad), bad)


class GresTests(unittest.TestCase):
    def test_every_spelling_this_cluster_produces(self):
        self.assertEqual(plan._gres_items("gpu:a6000:4(S:0-1)"), [("a6000", 4)])
        self.assertEqual(plan._gres_items("gpu:a6000:0(IDX:N/A)"), [("a6000", 0)])
        self.assertEqual(plan._gres_items("gres/gpu:a6000:1"), [("a6000", 1)])
        self.assertEqual(plan._gres_items("gpu:2"), [(None, 2)])
        self.assertEqual(plan._gres_items("(null)"), [])
        self.assertEqual(plan._gres_items("gpu:a6000:2,gpu:a5000:1"), [("a6000", 2), ("a5000", 1)])

    def test_gpu_request_from_the_profile(self):
        self.assertEqual(plan.gpu_request({"gres": "gpu:a6000:1"}), ("a6000", 1))
        self.assertEqual(plan.gpu_request({"gres": "gpu:2"}), (None, 2))
        self.assertEqual(plan.gpu_request({}), (None, 0))

    def test_capacity_counts_idle_per_type(self):
        cap = plan.gpu_capacity(plan.parse_checks(NODES)["nodes"], "a6000")
        self.assertEqual((cap["total"], cap["idle"]), (4, 4))
        self.assertEqual(sorted(cap["by_type"]), ["5000_ada", "a5000", "a6000"])

    def test_a_drained_node_offers_nothing_however_its_gres_reads(self):
        text = ("NODE|gpu:a6000:4(S:0-1)|gpu:a6000:1(IDX:0)|idle\n"
                "NODE|gpu:a6000:4(S:0-1)|gpu:a6000:0(IDX:N/A)|drained\n")
        cap = plan.gpu_capacity(plan.parse_checks(text)["nodes"], "a6000")
        self.assertEqual((cap["total"], cap["idle"]), (8, 3))

    def test_an_unknown_type_is_absent_not_zero_capacity(self):
        cap = plan.gpu_capacity(plan.parse_checks(NODES)["nodes"], "h100")
        self.assertEqual((cap["total"], cap["idle"]), (0, 0))


class ParseTests(unittest.TestCase):
    def test_real_tagged_output(self):
        text = (SPACE + NODES +
                "P|/hpc/x/t.pdb|file|4096\n"
                "P|/hpc/x/out|dir|7\n"
                "P|/hpc/x/gone|missing|0\n"
                "MINE|62082172|PENDING|gres/gpu:a6000:1|8:00:00|scavenger-gpu\n")
        f = plan.parse_checks(text)
        self.assertEqual(f["space"], {"avail_gb": 100.0, "mount": "/hpc/group"})
        self.assertEqual(f["paths"]["/hpc/x/out"], {"kind": "dir", "size": 7})
        self.assertEqual(f["paths"]["/hpc/x/gone"]["kind"], "missing")
        self.assertEqual(len(f["mine"]), 1)
        self.assertEqual(f["mine"][0]["time_limit"], "8:00:00")
        self.assertEqual(len(f["nodes"]), 3)

    def test_noise_is_ignored_not_misread(self):
        f = plan.parse_checks("squeue: error: whatever\n\nP|/a|file|1\n")
        self.assertEqual(list(f["paths"]), ["/a"])
        self.assertEqual((f["mine"], f["nodes"], f["space"]), ([], [], None))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.t = FakeTransport(facts())
        self.ro = ReadOnlyTransport(self.t)

    def run_plan(self, tool="mpnn", params=None, **kw):
        params = params if params is not None else {"pdb": "/hpc/x/t.pdb", "chains": "A"}
        kw.setdefault("health", HEALTHY)
        return plan.plan(tool, params, PROF, self.ro, **kw)

    def status(self, p, cid):
        return next(c["status"] for c in p["checks"] if c["id"] == cid)

    # ---------------------------------------------------------------- it writes nothing
    def test_the_preflight_script_survives_the_read_only_transport(self):
        """The real guarantee, not a cosmetic one: ReadOnlyTransport refuses any `>` or write verb, so
        if checks_script ever grew one, this fails here instead of being refused in front of a user."""
        self.run_plan()
        self.assertEqual(len(self.t.calls), 1, "a plan must cost exactly one ssh round trip")
        cmd, stdin = self.t.calls[0]
        self.assertEqual(cmd, "bash -s")
        for verb in ("sbatch", "mkdir", "scancel", "rm ", "touch", "scp"):
            self.assertNotIn(verb, stdin)
        self.assertNotIn(">", stdin.replace("2>/dev/null", ""))

    def test_a_plan_makes_one_call_even_with_many_paths(self):
        self.run_plan("rfd1", {"pdb": "/hpc/x/t.pdb", "contigs": "[A1-100/0 60-80]",
                               "out_dir": "/hpc/x/out"})
        self.assertEqual(len(self.t.calls), 1)

    # ---------------------------------------------------------------- the token
    def test_token_is_the_script_hash_and_moves_with_any_field(self):
        a = self.run_plan(params={"pdb": "/hpc/x/t.pdb", "chains": "A"})
        self.assertEqual(a["plan_token"], plan.digest(a["script"]))
        b = self.run_plan(params={"pdb": "/hpc/x/t.pdb", "chains": "A", "num_seqs": "32"})
        self.assertNotEqual(a["plan_token"], b["plan_token"])
        self.assertIn("--num_seq_per_target 32", b["script"])

    def test_same_fields_same_run_id_same_token(self):
        """The run id carries the time, and it is inside the script, so the hash is only stable for a
        given run id. Submit must therefore re-render with the id it was given, not a fresh one."""
        p = self.run_plan()
        again = plan.digest(__import__("plain.core", fromlist=["core"]).render_sbatch(
            "mpnn", {"pdb": "/hpc/x/t.pdb", "chains": "A"}, PROF, p["run_dir"], {}))
        self.assertEqual(p["plan_token"], again)

    # ---------------------------------------------------------------- inputs
    def test_a_remote_input_is_used_in_place_and_not_uploaded(self):
        self.t.responses = facts("P|/hpc/x/t.pdb|file|4096\n")
        p = self.run_plan()
        self.assertEqual(p["uploads"], [])
        self.assertEqual(self.status(p, "input_pdb"), "pass")
        self.assertTrue(p["ok"])

    def test_a_missing_input_fails_the_plan(self):
        self.t.responses = facts("P|/hpc/x/t.pdb|missing|0\n")
        p = self.run_plan()
        self.assertEqual(self.status(p, "input_pdb"), "fail")
        self.assertFalse(p["ok"])
        self.assertIn("not on this computer and not on the cluster",
                      [c["message"] for c in p["checks"] if c["id"] == "input_pdb"][0])

    def test_a_local_input_is_listed_as_an_upload_with_its_real_size(self):
        local = str(ROOT / "tests" / "tiny.pdb")
        p = self.run_plan(params={"pdb": local, "chains": "A"})
        self.assertEqual([u["param"] for u in p["uploads"]], ["pdb"])
        self.assertEqual(p["uploads"][0]["bytes"], (ROOT / "tests" / "tiny.pdb").stat().st_size)
        self.assertTrue(p["uploads"][0]["remote"].endswith("/inputs/tiny.pdb"))
        self.assertEqual(self.status(p, "input_pdb"), "pass")

    def test_a_relative_path_is_refused_rather_than_resolved_somewhere(self):
        p = self.run_plan(params={"pdb": "t.pdb", "chains": "A"})
        self.assertEqual(self.status(p, "input_pdb"), "fail")

    # ---------------------------------------------------------------- directories
    def test_a_populated_output_directory_warns_because_tools_no_op_on_one(self):
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\nP|/hpc/x/out|dir|12\n")
        p = self.run_plan("rfd1", {"pdb": "/hpc/x/t.pdb", "contigs": "[A1-100/0 60-80]",
                                   "out_dir": "/hpc/x/out"})
        c = next(c for c in p["checks"] if c["id"] == "dir_/hpc/x/out")
        self.assertEqual(c["status"], "warn")
        self.assertTrue(c["confirm"])
        self.assertTrue(p["ok"], "a warning must not block a deliberate re-use")
        self.assertTrue(p["confirm_required"])

    def test_a_run_directory_that_already_has_content_is_a_hard_fail(self):
        """Checked directly: a plan's run id carries the current second, so a fixture keyed on it
        would only apply when the two calls land in the same second, and the test would pass by
        skipping itself the rest of the time."""
        d = "/hpc/group/runs/20261118_120000_mpnn"
        self.assertEqual(plan._rundir_check(d, plan.parse_checks("P|%s|dir|3\n" % d))["status"], "fail")
        self.assertEqual(plan._rundir_check(d, plan.parse_checks("P|%s|dir|0\n" % d))["status"], "pass")
        self.assertEqual(plan._rundir_check(d, plan.parse_checks(""))["status"], "pass")

    # ---------------------------------------------------------------- space
    def test_space_thresholds(self):
        for kb, expect in ((104857600, "pass"), (10485760, "warn"), (524288, "fail")):
            self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n", space="SPACE|%d|/hpc/group\n" % kb)
            p = self.run_plan()
            self.assertEqual(self.status(p, "space"), expect, kb)

    def test_space_is_unknown_rather_than_fine_when_df_says_nothing(self):
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n", space="")
        self.assertEqual(self.status(self.run_plan(), "space"), "unknown")

    # ---------------------------------------------------------------- GPU
    def test_own_gpu_jobs_above_one_ask_for_confirmation(self):
        mine = ("MINE|1|RUNNING|gres/gpu:a6000:1|8:00:00|dhvi-gpu\n"
                "MINE|2|PENDING|gres/gpu:a6000:1|8:00:00|dhvi-gpu\n")
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n" + mine)
        p = self.run_plan("rfd1", {"pdb": "/hpc/x/t.pdb", "contigs": "[A1-100/0 60-80]"})
        c = next(c for c in p["checks"] if c["id"] == "gpu_jobs")
        self.assertEqual((c["status"], c["confirm"]), ("warn", True))
        self.assertEqual(len(p["my_jobs"]), 2)

    def test_a_cpu_job_of_mine_does_not_count_as_a_gpu_job(self):
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\nMINE|9|RUNNING|N/A|1:00:00|common\n")
        p = self.run_plan("rfd1", {"pdb": "/hpc/x/t.pdb", "contigs": "[A1-100/0 60-80]"})
        self.assertEqual(self.status(p, "gpu_jobs"), "pass")

    def test_no_idle_gpu_of_the_requested_type_names_one_that_is_free(self):
        nodes = ("NODE|gpu:a6000:4(S:0-1)|gpu:a6000:4(IDX:0-3)|idle\n"
                 "NODE|gpu:a5000:4(S:0-1)|gpu:a5000:0(IDX:N/A)|idle\n")
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n", nodes=nodes)
        p = self.run_plan("rfd1", {"pdb": "/hpc/x/t.pdb", "contigs": "[A1-100/0 60-80]"})
        c = next(c for c in p["checks"] if c["id"] == "gpu_idle")
        self.assertEqual(c["status"], "warn")
        self.assertIn("a5000", c["hint"])

    def test_a_gpu_type_the_partition_does_not_have_at_all_fails(self):
        nodes = "NODE|gpu:a5000:4(S:0-1)|gpu:a5000:0(IDX:N/A)|idle\n"
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n", nodes=nodes)
        p = self.run_plan("rfd1", {"pdb": "/hpc/x/t.pdb", "contigs": "[A1-100/0 60-80]"})
        self.assertEqual(self.status(p, "gpu_idle"), "fail")
        self.assertFalse(p["ok"])

    def test_reserved_gpu_hours_come_from_the_walltime_not_from_hope(self):
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n")
        p = self.run_plan("rfd1", {"pdb": "/hpc/x/t.pdb", "contigs": "[A1-100/0 60-80]"})
        self.assertEqual(p["estimate"]["gpu_hours"], 12.0)          # profile: 12:00:00 x 1 GPU
        self.assertEqual(self.status(p, "gpu_hours"), "pass")
        long = self.run_plan("rfd1", {"pdb": "/hpc/x/t.pdb", "contigs": "[A1-100/0 60-80]"},
                             overrides={"time": "2-00:00:00"})
        self.assertEqual(long["estimate"]["gpu_hours"], 48.0)
        c = next(c for c in long["checks"] if c["id"] == "gpu_hours")
        self.assertEqual((c["status"], c["confirm"]), ("warn", True))

    def test_a_cpu_tool_is_asked_no_gpu_questions_at_all(self):
        self.t.responses = facts("P|/hpc/x/in.fa|file|10\n")
        p = self.run_plan("seqkit", {"args": "stats $IN", "infile": "/hpc/x/in.fa"})
        ids = [c["id"] for c in p["checks"]]
        for cid in ("gpu_jobs", "gpu_idle", "gpu_hours"):
            self.assertNotIn(cid, ids)
        self.assertIsNone(p["capacity"])
        self.assertEqual(p["slurm"]["partition"], "common")
        self.assertNotIn("gres", p["slurm"])

    def test_force_cpu_moves_a_gpu_tool_to_the_cpu_block(self):
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n")
        p = self.run_plan("rfd1", {"pdb": "/hpc/x/t.pdb", "contigs": "[A1-100/0 60-80]"},
                          overrides={"_force_cpu": True})
        self.assertFalse(p["slurm"]["gpu"])
        self.assertNotIn("--gres", p["script"])
        self.assertEqual(p["estimate"]["gpu_hours"], 0.0)

    # ---------------------------------------------------------------- access and history
    def test_a_blocked_tool_fails_the_plan_with_the_reason(self):
        health = {"tools": {"mpnn": {"status": "blocked",
                                     "problems": [{"key": "venv_path", "path": "/home/x/.local", "status": "NOACCESS"}]}}}
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n")
        p = self.run_plan(health=health)
        c = next(c for c in p["checks"] if c["id"] == "tool_access")
        self.assertEqual(c["status"], "fail")
        self.assertIn("closed to your account", c["message"])     # the cause, not the raw status word
        self.assertIn("/home/x/.local", c["message"])               # the path stays, for whoever debugs it
        self.assertIn("chmod 711", c["hint"])
        self.assertFalse(p["ok"])

    def test_the_plan_says_the_same_thing_the_tools_screen_says(self):
        """The hint is api.health's advice, not a second opinion written here: two screens that
        disagree about why a run is refused send the person to ask which one is right."""
        adv = {"cause": "its weights are not where your profile says it is", "path": "/g/w",
               "action": "ask OTHERGROUP to let your account in", "instead": ["esmfold2", "boltz"]}
        health = {"tools": {"mpnn": {"status": "blocked", "problems": [], "advice": adv}}}
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n")
        c = next(c for c in self.run_plan(health=health)["checks"] if c["id"] == "tool_access")
        self.assertIn(adv["cause"], c["message"])
        self.assertIn(adv["action"], c["hint"])
        self.assertIn("esmfold2, boltz", c["hint"])

    def test_access_not_checked_is_unknown_not_a_pass(self):
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n")
        self.assertEqual(self.status(self.run_plan(health=None), "tool_access"), "unknown")

    def test_a_health_reply_with_no_verdict_is_unknown_while_a_real_one_fails(self):
        """api.health marks a path it got no answer about as UNCHECKED and the tool as `missing`, which
        is indistinguishable from an empty reply. Only a verdict somebody actually gave may refuse."""
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n")
        silent = {"tools": {"mpnn": {"status": "missing",
                                     "problems": [{"key": "venv_path", "path": "/a", "status": "UNCHECKED"}]}}}
        real = {"tools": {"mpnn": {"status": "missing",
                                   "problems": [{"key": "venv_path", "path": "/a", "status": "MISSING"}]}}}
        self.assertEqual(self.status(self.run_plan(health=silent), "tool_access"), "unknown")
        self.assertEqual(self.status(self.run_plan(health=real), "tool_access"), "fail")
        self.assertEqual(self.status(self.run_plan(health={"tools": {}}), "tool_access"), "fail")

    def test_history_is_the_median_of_finished_runs_of_the_same_tool(self):
        runs = [{"tool": "mpnn", "state": "COMPLETED", "elapsed": "00:01:00"},
                {"tool": "mpnn", "state": "COMPLETED", "elapsed": "00:03:00"},
                {"tool": "mpnn", "state": "FAILED", "elapsed": "10:00:00"},
                {"tool": "rfd1", "state": "COMPLETED", "elapsed": "05:00:00"}]
        h = plan.history(runs, "mpnn")
        self.assertEqual((h["n"], h["median_hours"]), (2, 0.03))
        self.assertEqual(plan.history(runs, "boltz"), {"n": 0, "median_hours": None, "max_hours": None})

    def test_no_history_is_reported_as_none_not_as_zero(self):
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n")
        self.assertEqual(self.run_plan(runs=[])["estimate"]["history"]["median_hours"], None)

    # ---------------------------------------------------------------- failures
    def test_an_unreachable_cluster_is_an_api_error_not_an_empty_pass(self):
        t = ReadOnlyTransport(FakeTransport({}, returncode=255))
        with self.assertRaises(api.ApiError) as cm:
            plan.plan("mpnn", {"pdb": "/hpc/x/t.pdb", "chains": "A"}, PROF, t, health=HEALTHY)
        self.assertEqual(cm.exception.code, "cluster_unreachable")

    def test_an_adapter_refusal_is_raised_before_any_cluster_call(self):
        with self.assertRaises(SystemExit):
            plan.plan("rfd4", {"target": "/g/t.pdb", "mode": "hallucinate"}, PROF, self.ro, health=HEALTHY)
        self.assertEqual(self.t.calls, [], "a refused combination must not reach the cluster")

    def test_summary_json_is_one_sortable_line(self):
        self.t.responses = facts("P|/hpc/x/t.pdb|file|10\n")
        line = plan.summary_json(self.run_plan())
        self.assertNotIn("\n", line)
        d = json.loads(line)
        self.assertEqual(d["tool"], "mpnn")
        self.assertEqual(d["checks"]["tool_access"], "pass")
        self.assertNotIn("script", d, "the audit line must not inline a whole script")


if __name__ == "__main__":
    unittest.main()

"""Tests for plan_chain + submit_chain: the order, the dependency, and what a half-failed chain says.

FakeWriter everywhere, so nothing reaches ssh, scp or sbatch. The point being proved is that a chain
cannot be queued out of order, cannot be queued at all if any stage fails a check, that when a
later stage is refused the error names the jobs that are already in the queue, and that an AND-gate
waits for BOTH of its parents (which it could not: see the test that says so).
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import chain, submit                                          # noqa: E402
from plain.transport import FakeTransport, ReadOnlyTransport             # noqa: E402

PROF = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
HEALTHY = {"tools": {t: {"status": "ok", "problems": []} for t in
                     ("rfd3", "mpnn", "alphafast", "af3", "esmfold2", "rfd1",
                      # the filter stages run a stdlib script from scripts/, so they are healthy on
                      # any cluster that has had `launch.py push`
                      "filter_backbones", "filter_seqs", "filter_structures", "combine_targets")}}
NODES = "NODE|gpu:a6000:4(S:0-1)|gpu:a6000:0(IDX:N/A)|idle\n"
SPACE = "SPACE|104857600|/hpc/group\n"
FACTS = (SPACE + NODES + "P|/hpc/x/t.pdb|file|4096\n"
         + "P|/hpc/x/seqs|dir|4096\n")

STAGES = [
    {"tool": "rfd3", "params": {"spec": "/hpc/x/t.pdb", "num_designs": "2"}},
    {"tool": "mpnn", "params": {}},
    {"tool": "alphafast", "params": {}},
]


class Base(unittest.TestCase):
    def setUp(self):
        self.t = FakeTransport({"p_info": FACTS})
        self.store = submit.PlanStore()
        self.w = submit.FakeWriter(job_ids=["111", "222", "333"])
        self.log = Path(tempfile.mkdtemp()) / "audit.log"

    def planned(self, stages=None):
        c = chain.plan_chain(stages or STAGES, PROF, ReadOnlyTransport(self.t), health=HEALTHY)
        for p in c["stages"]:
            self.store.remember(p, p["params"], p.get("overrides") or {})
        return c

    def send(self, c, **kw):
        kw.setdefault("log", str(self.log))
        return submit.submit_chain([p["plan_token"] for p in c["stages"]], self.store, PROF, self.w, **kw)


class ChainSubmitTests(Base):
    def test_every_stage_waits_for_the_one_it_follows(self):
        c = self.planned()
        self.assertTrue(c["ok"], [ch for p in c["stages"] for ch in p["checks"] if ch["status"] == "fail"])
        r = self.send(c)
        deps = [call[3] for call in self.w.calls if call[0] == "send"]
        self.assertEqual(deps, [None, "111", "222"],
                         "stage 1 waits for nothing, then each stage waits for the job before it")
        self.assertEqual([s["job_id"] for s in r["stages"]], ["111", "222", "333"])

    def test_an_and_gate_waits_for_both_of_its_parents(self):
        """Found by submitting one. `job_of.get(after)` with after=[1, 2] raised "unhashable type:
        'list'", so the dual-target shape, the one preset that carries pipeline_bdark's method,
        planned clean and then crashed at submit every single time. Nothing had ever sent one.

        afterok:A:B is also the semantics wanted rather than a convenience: a gate that ran after
        one side had failed would rank a single target and present it as a weakest link."""
        self.w = submit.FakeWriter(job_ids=["111", "222", "333", "444"])
        dual = [{"tool": "filter_seqs", "params": {"in_dir": "/hpc/x/seqs"}, "root": True},
                {"tool": "af3", "params": {"target_pdb": "/hpc/x/t.pdb"}, "label": "primary"},
                {"tool": "af3", "params": {"target_pdb": "/hpc/x/t.pdb"}, "label": "secondary",
                 "after": 0},
                {"tool": "combine_targets", "params": {"min_weakest": "0.7"}, "after": [1, 2]}]
        c = self.planned(dual)
        self.assertTrue(c["ok"], [ch for p in c["stages"] for ch in p["checks"]
                                  if ch["status"] == "fail"])
        r = self.send(c)
        deps = [call[3] for call in self.w.calls if call[0] == "send"]
        self.assertEqual(deps, [None, "111", "111", "222:333"],
                         "the gate names both predictor jobs; the two predictors both wait for the "
                         "root stage that produced the sequences")
        self.assertEqual(r["stages"][3]["after"], [1, 2], "and the record keeps both parents")
        self.assertEqual(r["stages"][3]["dependency"], "222:333")

    def test_a_gate_whose_parent_has_no_job_id_names_every_missing_one(self):
        """The other half: the refusal has to read correctly for two parents as well, and it is
        reached when a stage is submitted out of order."""
        dual = [{"tool": "filter_seqs", "params": {"in_dir": "/hpc/x/seqs"}, "root": True},
                {"tool": "af3", "params": {"target_pdb": "/hpc/x/t.pdb"}},
                {"tool": "af3", "params": {"target_pdb": "/hpc/x/t.pdb"}, "after": 0},
                {"tool": "combine_targets", "params": {}, "after": [1, 2]}]
        c = self.planned(dual)
        tokens = [c["stages"][i]["plan_token"] for i in (0, 3)]     # the gate without its parents
        with self.assertRaises(submit.SubmitError) as e:
            submit.submit_chain(tokens, self.store, PROF, self.w, log=str(self.log))
        self.assertEqual(e.exception.code, "chain_broken")
        self.assertIn("stages 2, 3", str(e.exception.message))

    def test_the_conversion_step_is_in_the_script_that_is_sent(self):
        """A chained stage's prelude is part of the reviewed script, so it must survive the re-render."""
        c = self.planned()
        self.send(c)
        sent = [call[2] for call in self.w.calls if call[0] == "send"]
        self.assertIn("rfd3_to_pdb.py", sent[1])
        self.assertIn("make_af3_inputs.py", sent[2])
        self.assertNotIn("rfd3_to_pdb.py", sent[0], "the first stage converts nothing")
        for script, p in zip(sent, c["stages"]):
            self.assertEqual(script, p["script"], "the bytes sent are the bytes shown")

    def test_one_failing_check_anywhere_queues_nothing(self):
        bad = [dict(STAGES[0], params={"spec": "/hpc/x/missing.pdb", "num_designs": "2"}), STAGES[1]]
        c = self.planned(bad)
        self.assertFalse(c["ok"])
        with self.assertRaises(submit.SubmitError) as cm:
            self.send(c)
        self.assertEqual(cm.exception.code, "plan_failed_checks")
        self.assertEqual(self.w.calls, [], "not even the healthy stage was queued")

    def test_a_refusal_midway_says_which_jobs_are_already_queued(self):
        self.w = submit.FakeWriter(job_ids=["111", "222"], fail="send")
        self.w.fail_after = 2
        c = self.planned()
        with self.assertRaises(submit.SubmitError) as cm:
            self.send(c)
        self.assertEqual(cm.exception.code, "sbatch_failed")
        self.assertIn("111", cm.exception.hint)
        self.assertIn("222", cm.exception.hint)
        self.assertIn("Cancel them", cm.exception.hint)

    def test_a_chain_of_one_is_just_a_run(self):
        c = self.planned([STAGES[0]])
        r = self.send(c)
        self.assertEqual([call[3] for call in self.w.calls if call[0] == "send"], [None])
        self.assertEqual(r["queued"][0]["tool"], "rfd3")

    def test_an_unknown_token_in_the_middle_queues_nothing(self):
        c = self.planned()
        tokens = [c["stages"][0]["plan_token"], "f" * 64]
        with self.assertRaises(submit.SubmitError) as cm:
            submit.submit_chain(tokens, self.store, PROF, self.w, log=str(self.log))
        self.assertEqual(cm.exception.code, "no_such_plan")
        self.assertEqual(self.w.calls, [])

    def test_an_empty_chain_is_refused(self):
        with self.assertRaises(submit.SubmitError) as cm:
            submit.submit_chain([], self.store, PROF, self.w)
        self.assertEqual(cm.exception.code, "no_such_plan")

    def test_the_run_record_says_which_stage_it_was_and_what_it_waited_for(self):
        """plain.json is what a re-run is rebuilt from, so a stage has to know its own place."""
        c = self.planned()
        self.send(c)
        records = [json.loads(call[2]) for call in self.w.calls
                   if call[0] == "put_text" and call[1].endswith("plain.json")]
        self.assertEqual([r["chain"]["stage"] for r in records], [0, 1, 2])
        self.assertEqual([r["chain"]["after"] for r in records], [None, 0, 1])
        self.assertEqual([r["chain"]["dependency"] for r in records], [None, "111", "222"])

"""Run:  python -m unittest optimization.tests.test_optimization -v     (from the repository root; no cluster, no network)"""
import csv
import json
import os
import shutil
import tempfile
import unittest

from optimization import config as C
from optimization import monitor as M
from optimization import objective as O
from optimization import sampler as P
from optimization import structure as ST
from optimization.backends.mock import MockBackend, preferred, synthetic_complex
from optimization.engine import Engine, EngineError

SEQ = "".join("ACDEFGHIKLMNPQRSTVWY"[(i * 7) % 20] for i in range(30))
TARGETS = [{"name": "human", "entities": [{"ids": ["A"], "sequence": "G" * 40}]}, {"name": "mouse", "entities": [{"ids": ["A"], "sequence": "G" * 40}]}]


def make_cfg(tmp, **over):
    cx = os.path.join(tmp, "cx.pdb")
    synthetic_complex(cx, SEQ)
    cfg = {"name": "t", "binder": {"chain": "D", "sequence": SEQ, "structure": cx}, "targets": TARGETS, "rounds": 5,
           "design": {"num_seqs": 24, "parents": 2, "temps": [0.1, 0.3]}, "select": {"predict_budget": 8}, "predict": {"chunk_size": 4},
           "constraints": {"forbid": "C", "max_ala_frac": 0.5, "max_run": 6}}
    for k, v in over.items():
        cfg[k] = {**cfg.get(k, {}), **v} if isinstance(v, dict) else v
    return cfg


class StructureTests(unittest.TestCase):
    def test_interface_and_renumbering(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "c.pdb")
            synthetic_complex(p, SEQ)
            s = ST.read_structure(p)
            self.assertEqual(s.sequence("D"), SEQ)
            self.assertEqual(ST.facing_positions(s, "D", ["A"], 5.0), list(range(1, 16)))       # first half is 4 A away, second half 25 A
            out = os.path.join(t, "n.pdb")
            sizes = ST.write_complex_pdb(s, ["A", "D"], out)
            self.assertEqual(sizes, {"A": 40, "D": 30})
            self.assertEqual(ST.read_structure(out).sequence("D"), SEQ)

    def test_fixed_positions_are_one_based_complement(self):
        j = P.mpnn_fixed_positions("stem", "D", 6, [2, 3])
        self.assertEqual(j, {"stem": {"D": [1, 4, 5, 6]}})


class ObjectiveTests(unittest.TestCase):
    def test_weakest_link_and_gate(self):
        good = {"ipsae": 0.7, "pdockq": 0.6, "iptm": 0.8, "ptm": 0.8, "iface_plddt": 80}
        bad = {"ipsae": 0.2, "pdockq": 0.6, "iptm": 0.8, "ptm": 0.8, "iface_plddt": 80}
        r = O.evaluate({"human": good, "mouse": bad}, "af3", {"agg": "min"}, ["human", "mouse"])
        self.assertEqual(r["limiting"], "mouse")
        self.assertFalse(r["gate_pass"])
        self.assertAlmostEqual(r["objective"], r["per_target"]["mouse"])
        both = O.evaluate({"human": good, "mouse": good}, "af3", {}, ["human", "mouse"])
        self.assertTrue(both["gate_pass"])

    def test_contrast_rewards_pos_and_penalises_neg(self):
        hi = {"ipsae": 0.8, "pdockq": 0.6, "iptm": 0.8, "ptm": 0.8, "iface_plddt": 80}
        lo = {"ipsae": 0.1, "pdockq": 0.1, "iptm": 0.3, "ptm": 0.8, "iface_plddt": 60}
        cfg = {"agg": "contrast", "contrast": {"pos": "g12d", "neg": "wt", "weight": 1.0}}
        spec = O.evaluate({"g12d": hi, "wt": lo}, "af3", cfg, ["g12d", "wt"])
        generic = O.evaluate({"g12d": hi, "wt": hi}, "af3", cfg, ["g12d", "wt"])
        self.assertGreater(spec["objective"], 0.3)
        self.assertAlmostEqual(generic["objective"], 0.0, places=6)
        self.assertEqual(spec["limiting"], "g12d")
        self.assertTrue(spec["gate_pass"])          # the gate looks at g12d only; wt is allowed to fail it
        self.assertGreater(O.rank_key(spec), O.rank_key(generic))

    def test_missing_target_cannot_win(self):
        r = O.evaluate({"human": {"ipsae": 0.9, "pdockq": 0.9, "iptm": 0.9}}, "af3", {}, ["human", "mouse"])
        self.assertIsNone(r["objective"])

    def test_esmfold2_renormalises_without_ipsae(self):
        v = O.target_objective({"iptm": 0.8, "pdockq": 0.6, "iface_plddt": 80, "ptm": 0.8}, O.DEFAULT_WEIGHTS["esmfold2"])
        self.assertTrue(0.6 < v < 0.85)


class MonitorTests(unittest.TestCase):
    def H(self, *best):
        return [{"round": i, "best": b, "topk_mean": b - 0.05} for i, b in enumerate(best)]

    def test_assess(self):
        self.assertEqual(M.assess(self.H(0.4, 0.5, 0.6))["status"], "improving")
        self.assertEqual(M.assess(self.H(0.4, 0.5, 0.5, 0.5))["status"], "plateau")
        h = self.H(0.4, 0.6, 0.6)
        h[-1]["topk_mean"] = 0.3
        h.append({"round": 3, "best": 0.6, "topk_mean": 0.2})
        self.assertIn(M.assess(h, patience=5)["status"], ("declining",))

    def test_allocate_exact_and_floored(self):
        arms = ["a", "b", "c"]
        a = M.allocate(arms, {"a": (9, 10), "b": (0, 10), "c": (1, 10)}, 30, 0.1)
        self.assertEqual(sum(a.values()), 30)
        self.assertTrue(all(v >= 3 for v in a.values()))
        self.assertGreater(a["a"], a["b"])


class SamplerTests(unittest.TestCase):
    def test_check_rules(self):
        parent = "AQDEFGHIKL"
        c, s = {"forbid": "C", "max_ala_frac": 0.3, "max_run": 3}, {"min_changes": 1, "max_change_frac": 0.5}
        mut = {2, 3, 4}
        self.assertIsNone(P.check("AWDEFGHIKL", parent, mut, c, s))
        self.assertEqual(P.check(parent, parent, mut, c, s), "identical to parent")
        self.assertEqual(P.check("AWDEFGHIKM", parent, mut, c, s), "changed a fixed position")
        self.assertEqual(P.check("AWWWWGHIKL", parent, {2, 3, 4, 5}, c, s), "homopolymer run")
        self.assertEqual(P.check("AQCEFGHIKL", parent, {3}, c, s), "forbidden residue")

    def test_limits_the_parent_already_breaks_do_not_reject_every_child(self):
        parent = "ACDEFGHIKL"                                     # carries a Cys at a FIXED position
        c, s = {"forbid": "C", "max_ala_frac": 0.3}, {"min_changes": 1}
        self.assertIsNone(P.check("ACWEFGHIKL", parent, {3}, c, s))
        self.assertEqual(P.check("ACDEFGHIKC", parent, {10}, c, s), "forbidden residue")

    def test_parse_fasta_drops_native(self):
        txt = ">native, score=1.0\nAAAA\n>T=0.2, sample=1, score=0.9, global_score=1.1, seq_recovery=0.5\nAAGA\n"
        r = P.parse_mpnn_fasta(txt)
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0][0], "AAGA")
        self.assertEqual(r[0][1]["global_score"], 1.1)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.w = os.path.join(self.t, "run")

    def tearDown(self):
        shutil.rmtree(self.t, ignore_errors=True)

    def engine(self, **kw):
        cfg = make_cfg(self.t, **kw)
        be = MockBackend(self.w, target_offsets={"mouse": -0.03})
        return Engine.init(self.w, cfg, be, log=lambda m: None), be

    def test_five_rounds_improve_and_report(self):
        e, be = self.engine()
        e.run(poll=0, sleep=lambda s: None)
        st = e.st
        self.assertEqual(st["round"], 5)
        self.assertIn("round budget", st["stop_reason"])
        best_curve = [h["best"] for h in st["history"]]
        self.assertEqual(len(best_curve), 6)
        self.assertGreater(best_curve[-1], best_curve[0] + 0.05)                       # real improvement over the baseline
        self.assertTrue(all(b2 >= b1 - 1e-9 for b1, b2 in zip(best_curve, best_curve[1:])) or max(best_curve) == best_curve[-1])
        for f in ("designs.csv", "trend.csv", "best.fasta"):
            self.assertTrue(os.path.exists(os.path.join(self.w, f)), f)
        rows = list(csv.DictReader(open(os.path.join(self.w, "designs.csv"))))
        self.assertEqual(len({r["sequence"] for r in rows}), len(rows))                 # no sequence evaluated twice
        # ONLY interface positions (first half) ever changed relative to the baseline
        base = st["designs"]["p0"]["seq"]
        for d in st["designs"].values():
            self.assertTrue(all(a == b for a, b in zip(d["seq"][15:], base[15:])), d["id"])

    def test_resume_and_extend(self):
        e, be = self.engine(rounds=2)
        e.step()                                   # a partial sitting
        e2 = Engine.load(self.w, MockBackend(self.w, target_offsets={"mouse": -0.03}), log=lambda m: None)   # a fresh process
        e2.run(poll=0, sleep=lambda s: None)
        self.assertEqual(e2.st["round"], 2)
        e2.extend(3)
        self.assertIsNone(e2.st["stop_reason"])
        e2.run(poll=0, sleep=lambda s: None)
        self.assertEqual(e2.st["round"], 5)

    def test_dry_run_changes_nothing(self):
        cfg = make_cfg(self.t)
        e = Engine.init(self.w, cfg, MockBackend(self.w, dry_run=True), log=lambda m: None)
        before = json.dumps(e.st, sort_keys=True)
        e.step()
        self.assertEqual(json.dumps(__import__("optimization.state", fromlist=["x"]).load(self.w), sort_keys=True), before)

    def test_failed_design_blocks_then_retry_recovers(self):
        cfg = make_cfg(self.t, rounds=1)
        be = MockBackend(self.w, fail_first_design=True)
        e = Engine.init(self.w, cfg, be, log=lambda m: None)
        e.run(poll=0, sleep=lambda s: None)
        self.assertIn("failed", e.st["error"])
        e.retry()
        e.run(poll=0, sleep=lambda s: None)
        self.assertEqual(e.st["round"], 1)

    def test_waiting_backend_is_polled(self):
        cfg = make_cfg(self.t, rounds=1)
        e = Engine.init(self.w, cfg, MockBackend(self.w, wait_polls=2), log=lambda m: None)
        e.run(poll=0, sleep=lambda s: None)
        self.assertEqual(e.st["round"], 1)

    def test_stop_on_plateau(self):
        cfg = make_cfg(self.t, rounds=30, monitor={"stop_on_plateau": True, "patience": 2, "min_rounds": 2, "min_delta": 0.5})
        e = Engine.init(self.w, cfg, MockBackend(self.w), log=lambda m: None)
        e.run(poll=0, sleep=lambda s: None)
        self.assertIn("plateau", e.st["stop_reason"])
        self.assertLess(e.st["round"], 10)

    def test_wrong_sequence_is_rejected_at_init(self):
        cfg = make_cfg(self.t)
        cfg["binder"]["sequence"] = SEQ[::-1]
        with self.assertRaises(EngineError):
            Engine.init(self.w, cfg, MockBackend(self.w), log=lambda m: None)

    def test_screen_stage_promotes_subset(self):
        cfg = make_cfg(self.t, rounds=1, screen={"predictor": "esmfold2", "keep": 3}, select={"predict_budget": 8})
        e = Engine.init(self.w, cfg, MockBackend(self.w), log=lambda m: None)
        e.run(poll=0, sleep=lambda s: None)
        scored = [d for d in e.st["designs"].values() if d["round"] == 1 and d.get("objective") is not None]
        screened = [d for d in e.st["designs"].values() if d["round"] == 1 and d.get("screen_obj") is not None]
        self.assertEqual(len(scored), 3)
        self.assertGreater(len(screened), 3)


if __name__ == "__main__":
    unittest.main()

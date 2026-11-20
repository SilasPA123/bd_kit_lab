"""Tests for plain/presets.py.

A preset is a claim about how one of the real pipelines is run, so these tests are mostly about the
claim staying true: every parameter it sets must still exist, every stage must still be chainable,
and a preset whose pipeline this kit cannot reproduce must refuse rather than approximate.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import chain, presets                                         # noqa: E402
from plain.registry import REGISTRY                                      # noqa: E402
from plain.transport import FakeTransport, ReadOnlyTransport             # noqa: E402

PROF = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
HEALTHY = {"tools": {t: {"status": "ok", "problems": []} for t in REGISTRY}}
FACTS = ("SPACE|104857600|/hpc/group\n"
         "NODE|gpu:a6000:4(S:0-1)|gpu:a6000:0(IDX:N/A)|idle\n"
         "P|/hpc/x/t.pdb|file|4096\n")
BRIEF = {"target": "/hpc/x/t.pdb", "target_chain": "A", "target_range": "310-503",
         "hotspots": "A384,A408"}


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        self.stage = Path(tempfile.mkdtemp())

    def test_every_parameter_a_preset_sets_still_exists(self):
        """The check that earns its keep: `temperature` vs `temp` cost one run to notice."""
        for p in presets.PRESETS:
            self.assertEqual(presets.dropped_params(p.name), [],
                             "%s sets a parameter no adapter has any more" % p.name)

    def test_every_stage_of_every_preset_is_actually_chainable(self):
        for p in presets.PRESETS:
            for i in range(1, len(p.stages)):
                prev, here = p.stages[i - 1]["tool"], p.stages[i]["tool"]
                self.assertIsNotNone(chain.link_for(prev, here),
                                     "%s chains %s after %s, which has no link" % (p.name, here, prev))

    def test_every_preset_names_what_it_does_not_do(self):
        for p in presets.PRESETS:
            self.assertTrue(p.missing, "%s claims to reproduce a pipeline exactly" % p.name)
            self.assertTrue(p.source, "%s does not say where its settings came from" % p.name)

    def test_the_catalogue_is_json_and_carries_the_gaps(self):
        c = presets.catalogue()
        json.dumps(c)
        by = {p["name"]: p for p in c}
        self.assertEqual(by["plain_funnel"]["tools"], ["rfd3", "mpnn", "esmfold2"])
        self.assertTrue(by["opt_v2"]["missing"])
        self.assertFalse(by["bdark"]["available"])


class ExpandTests(unittest.TestCase):
    def setUp(self):
        self.stage = Path(tempfile.mkdtemp())

    def expand(self, name, extra=None):
        v = dict(BRIEF)
        v.update(extra or {})
        return presets.expand(name, v, staging=self.stage)

    def test_a_preset_fills_the_first_stage_from_the_brief_and_the_rest_from_itself(self):
        r = self.expand("plain_funnel")
        self.assertTrue(r["ok"], r["problems"])
        self.assertEqual([s["tool"] for s in r["stages"]], ["rfd3", "mpnn", "esmfold2"])
        self.assertEqual([s["after"] for s in r["stages"]], [None, 0, 1])
        self.assertEqual(r["stages"][0]["params"]["pdb"], "/hpc/x/t.pdb")
        self.assertEqual(r["stages"][0]["params"]["step_scale"], "2.0", "the preset's own sampling")
        self.assertEqual(r["stages"][1]["params"]["num_seqs"], "4")
        self.assertEqual(r["stages"][2]["params"], {}, "the predictor's input comes from the wiring")

    def test_the_brief_wins_over_the_presets_suggestion(self):
        r = self.expand("opt_v2", {"num_designs": 4})
        self.assertEqual(r["stages"][0]["params"]["n_batches"], "4",
                         "48 is what the preset suggests, 4 is what was typed")

    def test_the_preset_default_is_used_when_nothing_was_typed(self):
        r = self.expand("opt_v2", {"num_designs": ""})
        self.assertEqual(r["stages"][0]["params"]["n_batches"], "48")

    def test_a_brief_problem_stops_the_expansion(self):
        r = self.expand("plain_funnel", {"hotspots": "not a residue"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["stages"], [])
        self.assertEqual([p["param"] for p in r["problems"]], ["hotspots"])

    def test_an_unreproducible_preset_refuses_instead_of_approximating(self):
        r = presets.expand("bdark", BRIEF, staging=self.stage)
        self.assertFalse(r["ok"])
        self.assertEqual(r["stages"], [])
        self.assertEqual(r["problems"][0]["code"], "preset_unavailable")
        self.assertIn("single target", r["problems"][0]["message"])
        self.assertTrue(r["preset"]["missing"], "the gaps are still shown, so the ask is answerable")

    def test_an_unknown_preset_is_refused(self):
        r = presets.expand("nope", BRIEF, staging=self.stage)
        self.assertEqual(r["problems"][0]["code"], "unknown_preset")

    def test_the_notes_say_why_each_stage_is_set_up_that_way(self):
        r = self.expand("plain_funnel")
        stages_with_notes = {n.get("stage") for n in r["notes"] if "stage" in n}
        self.assertEqual(stages_with_notes, {0, 1, 2}, "every stage explains itself")

    def test_an_expanded_preset_plans_cleanly_against_a_healthy_cluster(self):
        """End to end: preset -> brief -> stages -> a plan whose every check passes."""
        r = self.expand("plain_funnel", {"num_designs": 2})
        t = ReadOnlyTransport(FakeTransport({"p_info": FACTS}))
        c = chain.plan_chain(r["stages"], PROF, t, health=HEALTHY)
        fails = [(p["tool"], ch["id"], ch["message"]) for p in c["stages"] for ch in p["checks"]
                 if ch["status"] == "fail"]
        self.assertEqual(fails, [])
        self.assertTrue(c["ok"])
        self.assertEqual(c["stages"][2]["params"]["designed_chains"], "B",
                         "ESMFold2 must score the designed chain, not the target")


if __name__ == "__main__":
    unittest.main()

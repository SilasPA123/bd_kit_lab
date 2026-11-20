"""Tests for plain/presets.py.

A preset is a claim about how one of the real pipelines is run, so these tests are mostly about the
claim staying true: every parameter it sets must still exist, every step must still be wireable
(filters and multi-parent AND-gates included), and a preset whose pipeline this kit cannot reproduce
must refuse rather than approximate.

The shape they check changed when filters arrived. A preset used to be a list of tools that ran one
after another; it is a pipeline now, so "chainable" is asked of the whole graph through
`pipeline.normalise` instead of of consecutive pairs, which is the only form that can answer it for
a root step or for an AND-gate with two parents.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import chain, pipeline, presets                                         # noqa: E402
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

    def test_every_step_of_every_preset_is_actually_wireable(self):
        """Every join a preset asserts has to exist in `chain.LINKS`, including the ones a pairwise
        walk cannot see: a root step that reads a directory, and an AND-gate with two parents."""
        for p in presets.PRESETS:
            _steps, problems = pipeline.normalise(p.steps)
            self.assertEqual([x["message"] for x in problems if x["severity"] == "error"], [],
                             "%s describes a pipeline that cannot be wired" % p.name)

    def test_a_filter_is_present_wherever_the_preset_claims_a_funnel(self):
        """The failure this file exists to prevent. Every preset but the declared smoke test used to
        carry a line admitting it dropped nothing between stages, which makes its output look like
        the named pipeline's output while not being comparable with it."""
        for p in presets.PRESETS:
            roles = [pipeline.role_of(s["tool"]) for s in p.steps]
            if p.name == "quick_screen":
                self.assertNotIn("filter", roles, "the no-filter preset is the one exception")
                continue
            self.assertIn("filter", roles, "%s claims a funnel and drops nothing" % p.name)

    def test_every_preset_names_what_it_does_not_do(self):
        for p in presets.PRESETS:
            self.assertTrue(p.missing, "%s claims to reproduce a pipeline exactly" % p.name)
            self.assertTrue(p.source, "%s does not say where its settings came from" % p.name)

    def test_the_catalogue_is_json_and_carries_the_gaps(self):
        c = presets.catalogue()
        json.dumps(c)
        by = {p["name"]: p for p in c}
        self.assertEqual(by["plain_funnel"]["tools"],
                         ["rfd3", "filter_backbones", "mpnn", "filter_seqs", "esmfold2",
                          "filter_structures", "af3"])
        self.assertTrue(by["opt_v2"]["missing"])
        self.assertTrue(all(s["does"] for s in by["opt_v2"]["steps"]),
                        "every step says what it does, which is what a flowchart node shows")

    def test_the_dual_target_preset_is_offered_and_says_what_it_needs(self):
        """It was `available=False` while a filter could not sit inside a chain and a stage could
        not have two parents. Both exist now, so the AND-gate is expressible and the gap that is
        left is the dual-target GENERATION, which is named in `missing` rather than approximated."""
        b = {p["name"]: p for p in presets.catalogue()}["bdark_validate"]
        self.assertTrue(b["available"])
        self.assertEqual(b["tools"][-1], "combine_targets")
        self.assertTrue(b["steps"][0]["root"], "it starts from sequences that already exist")
        asked = {(n["stage"], n["param"]) for n in b["needs"]}
        self.assertEqual(asked, {(0, "in_dir"), (1, "target_pdb"), (2, "target_pdb")})
        self.assertTrue(any("BindCraft" in m for m in b["missing"]),
                        "the generation gap is named, not hidden")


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
        self.assertEqual([s["tool"] for s in r["stages"]],
                         ["rfd3", "filter_backbones", "mpnn", "filter_seqs", "esmfold2",
                          "filter_structures", "af3"])
        self.assertEqual([s["after"] for s in r["stages"]], [None, 0, 1, 2, 3, 4, 5])
        self.assertEqual(r["stages"][0]["params"]["pdb"], "/hpc/x/t.pdb")
        self.assertEqual(r["stages"][0]["params"]["step_scale"], "2.0", "the preset's own sampling")
        self.assertEqual(r["stages"][2]["params"]["num_seqs"], "8")
        self.assertEqual(r["stages"][6]["params"], {"num_samples": "5"},
                         "the predictor's input comes from the wiring, not from the preset")

    def test_the_backbone_filter_gates_on_the_hotspots_the_generator_was_aimed_at(self):
        """The one value that has to travel from the brief into a later step. A gate on residues
        other than the ones the generator was given would reject work over a typo and look like a
        result."""
        r = self.expand("plain_funnel")
        self.assertEqual(r["stages"][1]["params"]["hotspots"], "A384,A408")
        self.assertEqual(r["stages"][1]["params"]["target_chain"], "A")
        self.assertTrue(any(n.get("param") == "hotspots" for n in r["notes"]),
                        "and it says so, because a value that appeared by itself is not auditable")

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
        """No preset is unavailable today, which is why this builds one: the mechanism is what keeps
        the next pipeline this kit cannot reproduce from being offered as something that merely
        resembles it, and a mechanism with no test is a mechanism that has stopped working."""
        p = presets.Preset(name="made_up", title="Made up", summary="x",
                           steps=[{"tool": "rfd3", "params": {}}],
                           missing=["everything"], source="this test",
                           available=False, reason="the method is not in this kit.")
        presets.PRESETS.append(p)
        presets.BY_NAME[p.name] = p
        try:
            r = presets.expand("made_up", BRIEF, staging=self.stage)
        finally:
            presets.PRESETS.remove(p)
            del presets.BY_NAME[p.name]
        self.assertFalse(r["ok"])
        self.assertEqual(r["stages"], [])
        self.assertEqual(r["problems"][0]["code"], "preset_unavailable")
        self.assertIn("not in this kit", r["problems"][0]["message"])
        self.assertTrue(r["preset"]["missing"], "the gaps are still shown, so the ask is answerable")

    def test_the_dual_target_preset_expands_into_a_real_and_gate(self):
        r = presets.expand("bdark_validate", {}, staging=self.stage)
        self.assertTrue(r["ok"], r["problems"])
        self.assertEqual([s["tool"] for s in r["stages"]],
                         ["filter_seqs", "af3", "af3", "combine_targets"])
        self.assertIsNone(r["stages"][0]["after"])
        self.assertTrue(r["stages"][0]["root"])
        self.assertEqual(r["stages"][1]["after"], 0)
        self.assertEqual(r["stages"][2]["after"], 0,
                         "the second target folds the SAME sequences, not the first one's output")
        self.assertEqual(r["stages"][3]["after"], [1, 2])
        self.assertEqual(r["stages"][3]["params"]["min_weakest"], "0.70")

    def test_the_dual_target_preset_says_which_fields_only_the_person_can_fill(self):
        r = presets.expand("bdark_validate", {}, staging=self.stage)
        asked = [n for n in r["notes"] if "you have to supply this" in n.get("message", "")]
        self.assertEqual({(n["stage"], n["param"]) for n in asked},
                         {(0, "in_dir"), (1, "target_pdb"), (2, "target_pdb")})

    def test_an_unknown_preset_is_refused(self):
        r = presets.expand("nope", BRIEF, staging=self.stage)
        self.assertEqual(r["problems"][0]["code"], "unknown_preset")

    def test_the_notes_say_why_each_stage_is_set_up_that_way(self):
        r = self.expand("plain_funnel")
        stages_with_notes = {n.get("stage") for n in r["notes"] if "stage" in n}
        self.assertEqual(stages_with_notes, set(range(len(r["stages"]))),
                         "every step explains itself, filters most of all: a threshold with no "
                         "account of where it came from is a number somebody made up")

    def test_an_expanded_preset_plans_cleanly_against_a_healthy_cluster(self):
        """End to end: preset -> brief -> stages -> a plan whose every check passes."""
        r = self.expand("plain_funnel", {"num_designs": 2})
        t = ReadOnlyTransport(FakeTransport({"p_info": FACTS}))
        c = chain.plan_chain(r["stages"], PROF, t, health=HEALTHY)
        fails = [(p["tool"], ch["id"], ch["message"]) for p in c["stages"] for ch in p["checks"]
                 if ch["status"] == "fail"]
        self.assertEqual(fails, [])
        self.assertTrue(c["ok"])
        self.assertEqual(c["stages"][4]["params"]["designed_chains"], "B",
                         "ESMFold2 must score the designed chain, not the target")
        self.assertTrue(c["stages"][6]["params"]["inputs"].endswith("/out/keep_inputs"),
                        "AF3 folds the gate's survivors, which is the point of a second predictor")

    def test_the_whole_dual_target_preset_plans_cleanly(self):
        r = presets.expand("bdark_validate", {}, staging=self.stage)
        for i, param, path in ((0, "in_dir", "/hpc/x/seqs"), (1, "target_pdb", "/hpc/x/t.pdb"),
                               (2, "target_pdb", "/hpc/x/lov2.pdb")):
            r["stages"][i]["params"][param] = path
        facts = FACTS + "P|/hpc/x/seqs|dir|0\nP|/hpc/x/lov2.pdb|file|4096\n"
        t = ReadOnlyTransport(FakeTransport({"p_info": facts}))
        c = chain.plan_chain(r["stages"], PROF, t, health=HEALTHY)
        fails = [(p["tool"], ch["id"], ch["message"]) for p in c["stages"] for ch in p["checks"]
                 if ch["status"] == "fail"]
        self.assertEqual(fails, [])
        self.assertIn("=", c["stages"][3]["params"]["dirs"],
                      "the AND-gate reads one labelled directory per target")


if __name__ == "__main__":
    unittest.main()

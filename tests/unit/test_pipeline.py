"""Tests for plain/pipeline.py, the composer behind the Pipeline tab.

This module answers five questions for the editor, and every one of them is a pure function of the
step list the editor holds: what can fill this role, what can be inserted here, what else could do
this step's job, what does the whole thing mean, and what will actually be run. Nothing is stored on
the server, so these tests are all "given this list, what does it say".

The invariants worth protecting, in the order they were learned:

- a legal position is legal because `chain.LINKS` says so, never because this module has a list of
  shapes. A test here asserts the derivation, not a hardcoded answer, so adding one link makes new
  positions legal everywhere at once and no test has to be edited to allow it;
- a step's one-line description must never be able to break the editor, AND must never swallow a
  bug. `describe` used to catch every exception, and a `p["key"]` that should have been
  `p.get("key", default)` showed up as a blank line instead of as a failure. Hence
  `test_every_description_survives_an_empty_parameter_set`, which is exactly what that bug was;
- an AND-gate with one parent is refused rather than quietly reduced to a single-target ranking.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import brief, chain, pipeline                                 # noqa: E402
from plain.registry import REGISTRY, ROLES                               # noqa: E402

BRIEF = {"target": "/hpc/x/t.pdb", "target_chain": "A", "target_range": "310-503",
         "hotspots": "A384,A408", "num_designs": 6, "binder_len": "60-100"}

FUNNEL = [{"tool": "rfd3", "params": {}},
          {"tool": "filter_backbones", "params": {}},
          {"tool": "mpnn", "params": {}},
          {"tool": "filter_seqs", "params": {}},
          {"tool": "esmfold2", "params": {}},
          {"tool": "filter_structures", "params": {"min_plddt": "70"}},
          {"tool": "af3", "params": {}}]


def steps(*tools):
    return [{"tool": t, "params": {}} for t in tools]


class CatalogueTests(unittest.TestCase):
    def test_the_catalogue_offers_the_three_roles_and_the_filters(self):
        c = pipeline.catalogue()
        json.dumps(c)
        self.assertEqual([r["role"] for r in c["roles"]], list(ROLES))
        for r in c["roles"]:
            self.assertTrue(r["tools"], "%s has nothing to offer" % r["role"])
            self.assertTrue(r["title"] and r["why"])
        self.assertTrue(c["filters"])
        self.assertEqual({f["role"] for f in c["filters"]}, {"filter"})

    def test_a_filter_is_never_offered_as_one_of_the_three_roles(self):
        """A filter is a decision about the step before it, not a step of the method. If it appeared
        in the structure-validation list, picking one would silently delete the prediction."""
        in_roles = {t["name"] for r in pipeline.catalogue()["roles"] for t in r["tools"]}
        self.assertEqual(in_roles & {f["name"] for f in pipeline.catalogue()["filters"]}, set())

    def test_health_is_passed_through_so_a_tool_is_marked_where_it_is_picked(self):
        health = {"tools": {"rfd3": {"status": "blocked", "problems": ["no weights"]}}}
        c = pipeline.catalogue(health=health)
        by = {t["name"]: t for r in c["roles"] for t in r["tools"]}
        self.assertEqual(by["rfd3"]["status"], "blocked")
        self.assertEqual(by["rfd1"]["status"], "unchecked", "silence is not a pass")

    def test_every_filter_in_the_registry_can_describe_itself(self):
        for f in pipeline.catalogue()["filters"]:
            self.assertTrue(f["describes"],
                            "%s would appear in the flowchart as a node saying nothing" % f["name"])


class DescribeTests(unittest.TestCase):
    def test_every_description_survives_an_empty_parameter_set(self):
        """The bug a broad `except` hid. A step that has just been added has no parameters yet, and
        that is exactly when the editor draws its node."""
        for tool in pipeline._DESCRIBE:
            text = pipeline.describe(tool, {})
            self.assertTrue(text, "%s describes itself as nothing when it has no parameters" % tool)
            self.assertNotIn("None", text, "%s shows a None to the person" % tool)

    def test_a_description_reads_back_the_numbers_it_was_given(self):
        self.assertIn("0.75", pipeline.describe("filter_structures", {"min_iptm": "0.75"}))
        self.assertIn("A384", pipeline.describe("filter_backbones", {"hotspots": "A384"}))
        self.assertIn("soluble", pipeline.describe("mpnn", {"soluble": "true"}))
        self.assertNotIn("soluble", pipeline.describe("mpnn", {"soluble": "false"}))

    def test_a_gate_that_is_switched_off_says_so_instead_of_claiming_a_threshold(self):
        """Every threshold is off at 0, and a filter with none of them on still ranks and reports.
        Saying "ipTM >= 0" would be a claim about a gate that is not gating."""
        self.assertEqual(pipeline.describe("filter_structures", {"min_iptm": "0"}), "report only")
        self.assertIn("ranking only", pipeline.describe("combine_targets", {"min_weakest": "0"}))

    def test_a_second_target_is_always_spelled_out(self):
        """A dual-target step that looked like a single-target one is the failure the AND-gate
        exists to catch, so it is never implicit in the description."""
        text = pipeline.describe("af3", {"target_pdb": "/hpc/t/lov2.pdb", "target_chain": "B"})
        self.assertIn("lov2.pdb", text)
        self.assertIn("chain B", text)
        self.assertNotIn("/hpc", text, "the path is shown by its name, the node is one line")

    def test_an_unknown_tool_describes_itself_as_nothing_rather_than_raising(self):
        self.assertEqual(pipeline.describe("nope", {}), "")


class NormaliseTests(unittest.TestCase):
    def test_a_linear_pipeline_needs_no_wiring_at_all(self):
        out, problems = pipeline.normalise(FUNNEL)
        self.assertEqual(problems, [])
        self.assertEqual([s["after"] for s in out], [None, 0, 1, 2, 3, 4, 5])
        self.assertEqual([s["role"] for s in out],
                         ["backbone", "filter", "sequence", "filter", "structure", "filter",
                          "structure"])

    def test_an_empty_pipeline_is_a_problem_not_an_empty_plan(self):
        _out, problems = pipeline.normalise([])
        self.assertEqual([p["code"] for p in problems], ["empty"])

    def test_a_pair_with_no_link_is_refused_with_the_reason(self):
        _out, problems = pipeline.normalise(steps("rfd3", "filter_structures"))
        codes = [p["code"] for p in problems]
        self.assertIn("no_link", codes)
        why = [p["message"] for p in problems if p["code"] == "no_link"][0]
        self.assertIn("step 2", why)
        self.assertTrue(len(why) > 40, "a refusal with no reason is indistinguishable from a bug")

    def test_an_and_gate_with_no_predictions_before_it_says_that_rather_than_no_link(self):
        """An AND-gate never defaults to the step before it: it looks for the structure steps, and
        with none there the useful answer is that it has nothing to compare, not that two particular
        tools do not join."""
        _out, problems = pipeline.normalise(steps("rfd3", "combine_targets"))
        self.assertEqual(sorted(p["code"] for p in problems), ["needs_parents", "orphan"])

    def test_the_and_gate_defaults_to_every_structure_step_before_it(self):
        out, problems = pipeline.normalise(
            [{"tool": "filter_seqs", "params": {}, "root": True},
             {"tool": "af3", "params": {}},
             {"tool": "af3", "params": {}, "after": 0},
             {"tool": "combine_targets", "params": {}}])
        self.assertEqual(problems, [])
        self.assertEqual(out[3]["after"], [1, 2], "both targets, in the order they were added")

    def test_two_predictors_in_a_row_are_refused_unless_the_second_is_pointed_back(self):
        """Why the dual-target preset gives its second predictor an explicit parent. By default a
        step follows the one before it, and folding a prediction is not a thing one can do: the
        second target has to read the same sequences, which means reading the sequence step."""
        _out, problems = pipeline.normalise(
            [{"tool": "filter_seqs", "params": {}, "root": True},
             {"tool": "af3", "params": {}},
             {"tool": "af3", "params": {}}])
        self.assertEqual([p["code"] for p in problems], ["no_link"])

    def test_an_and_gate_with_one_parent_is_refused_rather_than_ranked_alone(self):
        """With one target there is nothing to compare, and the ranking it would produce is the one
        the person already has. Silently accepting it would put an AND-gate label on it."""
        _out, problems = pipeline.normalise(
            [{"tool": "filter_seqs", "params": {}, "root": True},
             {"tool": "af3", "params": {}},
             {"tool": "combine_targets", "params": {}, "after": [1]}])
        self.assertIn("needs_parents", [p["code"] for p in problems])

    def test_a_root_step_reads_a_directory_instead_of_a_step(self):
        out, problems = pipeline.normalise(
            [{"tool": "filter_seqs", "params": {"in_dir": "/hpc/x/seqs"}, "root": True},
             {"tool": "af3", "params": {}}])
        self.assertEqual(problems, [])
        self.assertIsNone(out[0]["after"])
        self.assertEqual(out[1]["after"], 0)

    def test_a_step_after_the_first_with_nothing_to_read_is_an_orphan(self):
        _out, problems = pipeline.normalise(
            [{"tool": "rfd3", "params": {}},
             {"tool": "mpnn", "params": {}, "after": None, "root": False}])
        self.assertEqual([p["code"] for p in problems], [], "it follows the step before it")
        _out, problems = pipeline.normalise(
            [{"tool": "rfd3", "params": {}}, {"tool": "mpnn", "params": {}, "after": 5}])
        self.assertIn("bad_after", [p["code"] for p in problems])

    def test_an_unknown_tool_is_named_at_the_step_the_person_is_looking_at(self):
        _out, problems = pipeline.normalise(steps("rfd3", "nope"))
        self.assertEqual(problems[0]["code"], "unknown_tool")
        self.assertIn("step 2", problems[0]["message"])


class InsertTests(unittest.TestCase):
    def test_a_filter_can_be_inserted_exactly_where_the_links_allow_it(self):
        """Derived, not listed: the answer is recomputed from `chain.LINKS`, so this test asserts
        the derivation rather than a table that would have to be edited alongside it."""
        s = steps("rfd3", "mpnn", "esmfold2")
        for pos in range(len(s) + 1):
            r = pipeline.insertable(s, pos)
            for name in r["can"]:
                before = s[pos - 1]["tool"] if pos > 0 else None
                after = s[pos]["tool"] if pos < len(s) else None
                if before:
                    self.assertIsNotNone(chain.link_for(before, name))
                if after:
                    self.assertIsNotNone(chain.link_for(name, after))
            for bad in r["cannot"]:
                self.assertTrue(bad["why"], "%s is refused with no reason" % bad["tool"])

    def test_the_backbone_filter_fits_between_a_generator_and_mpnn(self):
        r = pipeline.insertable(steps("rfd3", "mpnn", "esmfold2"), 1)
        self.assertIn("filter_backbones", r["can"])
        self.assertNotIn("filter_structures", r["can"],
                         "there are no predictions yet, so there is nothing to gate")

    def test_the_confidence_gate_fits_between_two_predictors(self):
        r = pipeline.insertable(steps("rfd3", "mpnn", "esmfold2", "af3"), 3)
        self.assertIn("filter_structures", r["can"])

    def test_the_and_gate_is_only_offered_where_there_are_two_targets_to_compare(self):
        """Found by looking at the editor: it was offered in every gap, and inserting it would have
        put a step on the canvas that cannot be wired. The link check cannot catch this, because it
        asks about a pair of tools and this is a question about the graph."""
        one = steps("rfd3", "mpnn", "af3")
        no = {x["tool"]: x["why"] for x in pipeline.insertable(one, 3)["cannot"]}
        self.assertIn("combine_targets", no)
        self.assertIn("at least two structure steps", no["combine_targets"])
        two = [{"tool": "filter_seqs", "params": {}, "root": True},
               {"tool": "af3", "params": {}},
               {"tool": "af3", "params": {}, "after": 0}]
        self.assertIn("combine_targets", pipeline.insertable(two, 3)["can"])

    def test_a_refusal_carries_a_sentence_from_chain_why_not(self):
        r = pipeline.insertable(steps("rfd3", "mpnn"), 1)
        no = {x["tool"]: x["why"] for x in r["cannot"]}
        self.assertIn("filter_structures", no)
        self.assertTrue(no["filter_structures"].strip())


class AlternativeTests(unittest.TestCase):
    def test_a_generator_can_be_swapped_for_another_that_keeps_the_join(self):
        r = pipeline.alternatives(FUNNEL, 0)
        self.assertEqual(r["role"], "backbone")
        self.assertIn("rfd1", r["can"])
        for name in r["can"]:
            self.assertIsNotNone(chain.link_for(name, "filter_backbones"),
                                 "%s is offered but cannot hand over to the next step" % name)

    def test_a_predictor_can_be_swapped_for_another_predictor(self):
        r = pipeline.alternatives(FUNNEL, 4)
        self.assertEqual(r["role"], "structure")
        self.assertEqual(set(r["can"]) | {"esmfold2"}, {"af3", "alphafast", "esmfold2"})

    def test_a_filter_is_only_offered_other_filters(self):
        r = pipeline.alternatives(FUNNEL, 1)
        self.assertEqual(r["role"], "filter")
        for name in r["can"] + [x["tool"] for x in r["cannot"]]:
            self.assertEqual(REGISTRY[name]["category"], "filter")

    def test_a_tool_that_would_break_the_next_join_is_refused_with_the_reason(self):
        r = pipeline.alternatives(steps("bindcraft", "mpnn"), 0)
        no = {x["tool"]: x["why"] for x in r["cannot"]}
        self.assertIn("design_path", no.get("bindcraft", ""),
                      "BindCraft writes outside the run directory, and that is why")

    def test_an_index_outside_the_pipeline_answers_nothing_rather_than_raising(self):
        self.assertEqual(pipeline.alternatives(FUNNEL, 99), {"can": [], "cannot": []})


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.stage = Path(tempfile.mkdtemp())

    def build(self, s, brief=None):
        return pipeline.build({"brief": dict(brief if brief is not None else BRIEF), "steps": s},
                              staging=self.stage)

    def test_the_brief_fills_the_generator_in_that_tools_own_spelling(self):
        b = self.build(FUNNEL)
        self.assertTrue(b["ok"], b["problems"])
        self.assertEqual(b["stages"][0]["params"]["pdb"], "/hpc/x/t.pdb")
        self.assertTrue(b["stages"][0]["params"]["spec"], "rfd3 is driven by its own spec file")

    def test_the_hotspots_travel_from_the_brief_to_the_gate_that_checks_them(self):
        b = self.build(FUNNEL)
        self.assertEqual(b["stages"][1]["params"]["hotspots"], "A384,A408")
        note = [n for n in b["notes"] if n.get("param") == "hotspots"]
        self.assertTrue(note, "a value that appeared by itself cannot be audited")
        self.assertIn("aimed at", note[0]["message"])

    def test_the_gate_is_also_told_which_numbering_those_hotspots_are_in(self):
        """The residues alone are not enough, which cost a live run. The filter measures on the
        GENERATOR'S output, and RFD3 hands the target back renumbered from 1, so A384 was a residue
        of the target file and of nothing the filter could see: it reported "0 of the 0 hotspots"
        and threw away a backbone that was contacting two of them at 5.3 and 5.9 A. The span travels
        with the hotspots so the two numberings can be lined up by position."""
        b = self.build(FUNNEL)
        self.assertEqual(b["stages"][1]["params"]["target_span"], BRIEF["target_range"])
        note = [n for n in b["notes"] if n.get("param") == "target_span"]
        self.assertTrue(note)
        self.assertIn("renumber", note[0]["message"], "and the note gives the real reason")
        self.assertIn("rfd1 keeps it", note[0]["message"],
                      "naming the generator that does NOT renumber, because that is what makes the "
                      "mapping safe to apply to all of them")
        self.assertIn("numbered as in 310-503",
                      pipeline.describe("filter_backbones", b["stages"][1]["params"]),
                      "the flowchart node and the final check say it too")

    def test_a_value_typed_into_a_step_beats_one_the_brief_implied(self):
        s = [dict(x) for x in FUNNEL]
        s[1] = {"tool": "filter_backbones", "params": {"hotspots": "A999"}}
        b = self.build(s)
        self.assertEqual(b["stages"][1]["params"]["hotspots"], "A999")

    def test_a_pipeline_that_does_not_start_from_a_generator_says_the_target_went_nowhere(self):
        """Honesty about a field that was filled in and then not used. The dual-target pipeline
        starts from sequences, so the brief's target has nowhere to be written."""
        b = self.build([{"tool": "filter_seqs", "params": {"in_dir": "/hpc/x/s"}, "root": True},
                        {"tool": "af3", "params": {}}])
        self.assertTrue(b["ok"], b["problems"])
        self.assertTrue(any("not written anywhere" in n["message"] for n in b["notes"]))

    def test_a_pipeline_with_an_error_builds_no_stages_at_all(self):
        b = self.build(steps("rfd3", "combine_targets"))
        self.assertFalse(b["ok"])
        self.assertEqual(b["stages"], [])

    def test_a_brief_problem_is_reported_against_the_brief_not_the_step(self):
        b = self.build(FUNNEL, brief=dict(BRIEF, hotspots="not a residue"))
        self.assertFalse(b["ok"])
        self.assertEqual([p["param"] for p in b["problems"]], ["hotspots"])

    def test_what_build_returns_is_what_the_chain_takes(self):
        """The contract between the two modules: `plan_chain` normalises again, so a built pipeline
        has to survive that round trip unchanged."""
        b = self.build(FUNNEL)
        again, problems = chain.normalise(b["stages"])
        self.assertEqual([p for p in problems if p["severity"] == "error"], [])
        self.assertEqual([s["tool"] for s in again], [s["tool"] for s in b["stages"]])


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.stage = Path(tempfile.mkdtemp())

    def flow(self, s, brief=None):
        return pipeline.flow({"brief": dict(brief if brief is not None else BRIEF), "steps": s},
                             staging=self.stage)

    def test_the_flowchart_has_one_node_per_step_and_one_edge_per_join(self):
        f = self.flow(FUNNEL)
        json.dumps(f)
        self.assertTrue(f["ok"], f["problems"])
        self.assertEqual(len(f["nodes"]), len(FUNNEL))
        self.assertEqual([(e["from"], e["to"]) for e in f["edges"]],
                         [(0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (5, 6)])

    def test_every_node_says_what_it_does_and_whether_it_drops_anything(self):
        f = self.flow(FUNNEL)
        for n in f["nodes"]:
            self.assertTrue(n["does"], "%s is a node with no description" % n["tool"])
        self.assertEqual([n["index"] for n in f["nodes"] if n["drops"]], [1, 3, 5])

    def test_every_edge_carries_the_parameter_it_fills_and_the_links_own_sentence(self):
        """An arrow in a diagram is a claim that two steps fit together. Here it is the same object
        the submitted script is built from, so the claim is checkable."""
        f = self.flow(FUNNEL)
        for e in f["edges"]:
            self.assertTrue(e["note"], "edge %d->%d explains nothing" % (e["from"], e["to"]))
            self.assertTrue(e["param"], "edge %d->%d fills nothing" % (e["from"], e["to"]))
        by = {(e["from"], e["to"]): e for e in f["edges"]}
        self.assertEqual(by[(0, 1)]["param"], "in_dir")
        self.assertEqual(by[(5, 6)]["param"], "inputs")

    def test_an_edge_says_when_the_step_needs_the_repo_pushed_first(self):
        f = self.flow(FUNNEL)
        self.assertTrue(any(e["needs_push"] for e in f["edges"]),
                        "the conversions run out of $PLAIN_REPO/scripts, so somebody has to push")

    def test_the_dual_target_flow_fans_out_and_back_in(self):
        f = self.flow([{"tool": "filter_seqs", "params": {"in_dir": "/hpc/x/s"}, "root": True},
                       {"tool": "af3", "params": {"target_pdb": "/hpc/x/a.pdb"}},
                       {"tool": "af3", "params": {"target_pdb": "/hpc/x/b.pdb"}, "after": 0},
                       {"tool": "combine_targets", "params": {}}])
        self.assertTrue(f["ok"], f["problems"])
        self.assertEqual(sorted((e["from"], e["to"]) for e in f["edges"]),
                         [(0, 1), (0, 2), (1, 3), (2, 3)])
        self.assertTrue(f["nodes"][0]["root"])

    def test_a_broken_pipeline_still_draws_what_it_can_and_names_the_problem(self):
        """The editor has to show the graph while it is wrong, or there is nothing to fix on."""
        f = self.flow(steps("rfd3", "combine_targets"))
        self.assertFalse(f["ok"])
        self.assertEqual(len(f["nodes"]), 2)
        self.assertTrue(f["problems"])

    def test_the_flow_needs_no_cluster_and_touches_nothing(self):
        """`flow` is called on every keystroke in the editor, so it must be pure: no ssh, no profile,
        no run directory. It renders with a stand-in profile and the run ids are placeholders."""
        f = self.flow(FUNNEL)
        self.assertNotIn("/hpc/group", json.dumps(f["edges"]),
                         "a flowchart that quoted a real run directory would be claiming one exists")



class BriefRoles(unittest.TestCase):
    """The brief fields carry the roles the structure viewer keys off.

    This is the join between a python module and a page: `renderViewer` asks for the field whose
    role is "structure", "hotspots", "resrange" or "chain", and offers to write into exactly the
    ones it finds. A role dropped here does not break anything that would fail: the panel simply
    stops offering that write, with no error anywhere.
    """

    def test_the_four_roles_the_viewer_needs_are_declared(self):
        roles = {k: v.get("role") for k, v in brief.FIELDS.items()}
        self.assertEqual(roles.get("target"), "structure")
        self.assertEqual(roles.get("hotspots"), "hotspots")
        self.assertEqual(roles.get("target_range"), "resrange")
        self.assertEqual(roles.get("target_chain"), "chain")

    def test_the_brief_spells_hotspots_plainly(self):
        """The viewer writes `A522,A529,A536` unless the field says syntax=bracket. rfd1 wants
        them bracketed, but the brief is not rfd1: `brief.apply` is what re-spells them per tool,
        and a bracketed brief would be bracketed twice."""
        self.assertNotEqual(brief.FIELDS["hotspots"].get("syntax"), "bracket")

if __name__ == "__main__":
    unittest.main()

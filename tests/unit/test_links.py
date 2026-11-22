"""Every pair in `chain.LINKS` must wire, and the wiring must reach the script.

The link table is where a chain's knowledge lives: per pair of tools, which parameter to fill, from
which directory, and which conversion to insert first. `test_render_snapshots.py` covers every TOOL
on its own, which means a wrong lambda inside a LINK is invisible until somebody runs that exact
pair against the cluster. That is how the hotspot numbering bug got there: nothing had ever rendered
`rfd3 -> filter_backbones` with a real structure, and only 5 of the 23 pairs have ever run live.

So this pins the pairs, with no cluster. Four things per link, each of them a way a chain can fail
while every job exits 0:

- the downstream stage's input parameter gets FILLED (an empty one means the stage reads whatever
  its own parameters happened to say, which is usually a directory from an older run);
- the parameter it fills is one that tool actually DECLARES. A link filling a name no adapter reads
  wires perfectly and does nothing at all;
- the value points INSIDE this chain (the upstream run directory, or this stage's own when a
  conversion writes there), never at a path from somewhere else;
- the value reaches the rendered sbatch, so the job really is told about it.

    python -m unittest discover -s tests/unit -v
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import chain, core                                           # noqa: E402
from plain.adapters import ADAPTERS                                     # noqa: E402
from plain.registry import REGISTRY                                     # noqa: E402

PROF = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
IN = "/R/plain_runs/in"
DIRS = ["/R/plain_runs/s1", "/R/plain_runs/s2", "/R/plain_runs/s3", "/R/plain_runs/s4"]

#: Enough parameters for each tool to be the UPSTREAM stage of a pair. The downstream one needs
#: none: the point of a link is that it fills them.
UP = {
    "rfd1": dict(pdb=IN + "/t.pdb", contigs="[A1-100/0 60-80]", hotspots="[A30,A35]",
                 num_designs="2"),
    "rfd3": dict(spec=IN + "/spec.json", n_batches="2"),
    "rfd4": dict(target=IN + "/t.pdb", chain="A", hotspots="A56,A115", binder_len="50-80"),
    "filter_backbones": dict(in_dir=IN + "/bb", hotspots="A384,A408", binder_chain="B"),
    "mpnn": dict(pdb=IN + "/b.pdb", chains="B", num_seqs="2"),
    "filter_seqs": dict(in_dir=IN + "/seqs", best_per_backbone="1"),
    "af3": dict(inputs=IN + "/af3_in"),
    "alphafast": dict(inputs=IN + "/af3_in"),
    "esmfold2": dict(inputs=IN + "/af3_in", designed_chains="B"),
    "filter_structures": dict(in_dir=IN + "/pred", min_iptm="0.7", designed_chains="B"),
}


class LinkWiring(unittest.TestCase):
    def wire(self, stages):
        """Normalise first, then wire, which is the order `plan_chain` uses. `normalise` is what
        turns an implicit "follows the stage before it" into a real parent, so wiring raw steps
        would quietly wire nothing."""
        norm, problems = chain.normalise(stages)
        self.assertEqual([p for p in problems if p["severity"] == "error"], [],
                         "the fixture graph itself has to be legal")
        return chain.wire(norm, DIRS[:len(norm)], PROF)

    def render(self, stage, out):
        t = (PROF.get("tools") or {}).get(stage["tool"], {})
        return "".join(ADAPTERS[stage["tool"]](stage["params"], t, out, PROF))

    def check(self, upstream, downstream, stages, idx):
        """The four assertions, for the stage at `idx` of an already-wired chain."""
        wired, info = self.wire(stages)
        link = chain.link_for(upstream, downstream)
        entry = info[idx]
        self.assertIsNotNone(entry["filled"],
                             "%s -> %s wired nothing, so the stage would read its own stale "
                             "parameters" % (upstream, downstream))
        param, value = entry["filled"]["param"], entry["filled"]["value"]
        self.assertEqual(param, link.param)
        declared = REGISTRY[downstream].get("params") or {}
        self.assertIn(param, declared,
                      "%s -> %s fills %r, which %s does not declare, so the adapter ignores it"
                      % (upstream, downstream, param, downstream))
        self.assertTrue(any(d in value for d in DIRS),
                        "%s -> %s filled %r, which is not inside this chain"
                        % (upstream, downstream, value))
        script = self.render(wired[idx], DIRS[idx] + "/out")
        first = value.split()[0].split("=")[-1]       # a multi-parent value is LABEL=PATH pairs
        self.assertIn(first, script,
                      "%s -> %s filled %s but the rendered script never mentions it"
                      % (upstream, downstream, param))
        self.assertTrue(link.note.strip(), "%s -> %s has no note, and the editor shows it"
                        % (upstream, downstream))
        return wired, info

    def test_every_pair_in_the_table_wires_into_the_script(self):
        """All 23, generated from the table rather than listed, so a link added without a thought
        about its lambda fails here instead of on a node."""
        pairs = sorted(k for k in chain.LINKS if k[1] not in ("combine_targets",))
        self.assertGreaterEqual(len(pairs), 20, "the table shrank; was that intended?")
        for a, b in pairs:
            with self.subTest(link="%s -> %s" % (a, b)):
                self.check(a, b, [{"tool": a, "params": dict(UP[a])},
                                  {"tool": b, "params": {}}], 1)

    def test_the_and_gate_wires_one_labelled_directory_per_target(self):
        """`combine_targets` is the one stage with several parents, so it cannot be tested as a
        pair. Its value is LABEL=PATH per side, in parent order, which is the order its columns come
        out in, and both sides must be the same predictor (see the mixed-predictor tests)."""
        for pred in ("af3", "alphafast", "esmfold2"):
            with self.subTest(predictor=pred):
                stages = [{"tool": "filter_seqs", "params": {"in_dir": IN + "/seqs"}, "root": True},
                          {"tool": pred, "params": dict(UP[pred])},
                          {"tool": pred, "params": dict(UP[pred]), "after": 0},
                          {"tool": "combine_targets", "params": {}, "after": [1, 2]}]
                wired, info = self.check(pred, "combine_targets", stages, 3)
                value = info[3]["filled"]["value"]
                self.assertEqual(len(value.split()), 2, "one LABEL=PATH per target: %r" % value)
                self.assertTrue(all("=" in part for part in value.split()))
                self.assertIn(DIRS[1], value)
                self.assertIn(DIRS[2], value)

    def test_a_conversion_marks_what_it_is_about_to_write_as_pending(self):
        """A link whose prelude builds its own input must say so, or the preflight reports a path as
        missing when an earlier stage is supposed to create it, and a correct chain plans as broken.
        Pinned on the two pairs that convert: RFD3's mmCIF and ProteinMPNN's FASTA."""
        for a, b in (("rfd3", "filter_backbones"), ("filter_seqs", "af3")):
            with self.subTest(link="%s -> %s" % (a, b)):
                _wired, info = self.wire([{"tool": a, "params": dict(UP[a])},
                                          {"tool": b, "params": {}}])
                entry = info[1]
                self.assertTrue(entry["prelude"], "this pair needs a conversion")
                self.assertTrue(entry["needs_push"], "a conversion runs a script from scripts/")
                self.assertIn(entry["filled"]["value"], entry["pending"],
                              "the directory the conversion writes has to be pending")

    def test_the_filter_in_the_middle_does_not_hide_the_stage_before_it(self):
        """`_upstream`: a predictor after `filter_seqs` still has to learn which chain ProteinMPNN
        designed, and which backbones it designed on, by walking back past the filter. Without that
        a filter in the middle silently changes what the predictor folds."""
        with_filter = [{"tool": "rfd3", "params": dict(UP["rfd3"])},
                       {"tool": "mpnn", "params": dict(UP["mpnn"])},
                       {"tool": "filter_seqs", "params": {}},
                       {"tool": "esmfold2", "params": {}}]
        wired, info = self.wire(with_filter)
        self.assertEqual(wired[3]["params"].get("designed_chains"), "B",
                         "the designed chain comes from the mpnn stage, two steps back")
        # The predictor's `inputs` is its OWN directory, because the conversion runs inside its
        # job; which sequences it converts is in the prelude, and that is the filter's survivors.
        self.assertIn(DIRS[3], info[3]["filled"]["value"])
        prelude = " ".join(info[3]["prelude"])
        self.assertIn(DIRS[2] + "/out/seqs", prelude,
                      "the sequences converted are the filter's survivors, one step back")
        self.assertIn(DIRS[1] + "/inputs/backbones", prelude,
                      "and the target sequence comes from the CONVERTED backbones in the mpnn "
                      "stage's own inputs, the very files it designed on, not from the brief and "
                      "not from the generator's raw output: a FASTA can then never be paired with "
                      "the wrong target")


class MixedPredictors(unittest.TestCase):
    """An AND-gate whose sides were folded by different predictors.

    min(AF3 ipTM 0.85, ESMFold2 ipTM 0.29) is 0.29 whatever the two targets are doing, so a mixed
    pair turns "weakest target" into "most pessimistic predictor" and the other side stops being
    measured. Measured on this cluster 2026-11-20: ESMFold2 complex ipTM 0.20 to 0.47 on four
    backbones that had passed the hotspot gate, where AF3 sits at 0.7 to 0.9 for a real binder.

    It used to build clean, with no error and no warning, which is why there are three layers now.
    """

    def graph(self, first, second):
        return [{"tool": "filter_seqs", "params": {"in_dir": IN + "/s"}, "root": True},
                {"tool": first, "params": {}},
                {"tool": second, "params": {}, "after": 0},
                {"tool": "combine_targets", "params": {}, "after": [1, 2]}]

    def test_a_mixed_gate_is_refused_by_name(self):
        _n, problems = chain.normalise(self.graph("esmfold2", "af3"))
        bad = [p for p in problems if p["severity"] == "error"]
        self.assertEqual([p["code"] for p in bad], ["mixed_predictors"])
        self.assertIn("af3 and esmfold2", bad[0]["message"])
        self.assertIn("measures the predictor", bad[0]["message"],
                      "the reason has to say why, not just that it is not allowed")

    def test_the_same_predictor_on_both_sides_is_legal(self):
        _n, problems = chain.normalise(self.graph("af3", "af3"))
        self.assertEqual([p for p in problems if p["severity"] == "error"], [])

    def test_the_editor_does_not_offer_a_gate_it_would_then_refuse(self):
        from plain import pipeline
        steps = [{"tool": "filter_seqs", "params": {}, "root": True},
                 {"tool": "esmfold2", "params": {}},
                 {"tool": "af3", "params": {}, "after": 0}]
        r = pipeline.insertable(steps, 3)
        self.assertNotIn("combine_targets", r["can"])
        why = [x["why"] for x in r["cannot"] if x["tool"] == "combine_targets"][0]
        self.assertIn("different predictors", why)

    def test_two_of_the_same_predictor_are_offered(self):
        from plain import pipeline
        steps = [{"tool": "filter_seqs", "params": {}, "root": True},
                 {"tool": "af3", "params": {}},
                 {"tool": "af3", "params": {}, "after": 0}]
        self.assertIn("combine_targets", pipeline.insertable(steps, 3)["can"])


if __name__ == "__main__":
    unittest.main()

"""Validation of a parameter set against the schema. Pure: no cluster, no FastAPI."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import validate                                               # noqa: E402

from test_render_snapshots import CASES                                  # noqa: E402


def codes(problems):
    return sorted(p["code"] for p in problems)


class RealParameterSets(unittest.TestCase):
    def test_every_snapshot_case_is_accepted(self):
        """The fixtures that render the golden scripts must pass validation.

        This ties the three pieces together: if the schema says a parameter is required when the
        adapter does not need it, or types one wrongly, a known-good parameter set starts failing.
        """
        bad = []
        for tool, cases in sorted(CASES.items()):
            for case, (params, _ov) in sorted(cases.items()):
                for p in validate.errors(validate.validate(tool, params)):
                    bad.append("%s/%s: %s" % (tool, case, p["message"]))
        self.assertFalse(bad, "\n" + "\n".join(bad))

    def test_no_snapshot_case_raises_a_warning_either(self):
        bad = []
        for tool, cases in sorted(CASES.items()):
            for case, (params, _ov) in sorted(cases.items()):
                for p in validate.warnings(validate.validate(tool, params)):
                    bad.append("%s/%s: %s" % (tool, case, p["message"]))
        self.assertFalse(bad, "\n" + "\n".join(bad))


class Problems(unittest.TestCase):
    def test_a_typo_is_an_error_not_a_silent_default(self):
        p = validate.validate("rfd1", {"pdb": "/x.pdb", "contigs": "[A1-10/0 20]", "num_design": "20"})
        self.assertEqual(codes(p), ["unknown"])
        self.assertIn("num_designs", p[0]["message"])          # suggests the real name

    def test_missing_required(self):
        self.assertIn("missing", codes(validate.validate("mpnn", {"pdb": "/x.pdb"})))

    def test_empty_string_does_not_satisfy_a_required_parameter(self):
        self.assertIn("missing", codes(validate.validate("mpnn", {"pdb": "/x.pdb", "chains": ""})))

    def test_one_of_needs_exactly_one(self):
        neither = validate.validate("rfaa", {})
        self.assertIn("need_one_of", codes(neither))
        both = validate.validate("rfaa", {"fasta": "/a.fa", "config": "/c.yaml"})
        self.assertIn("too_many_of", codes(both))
        self.assertEqual(codes(validate.validate("rfaa", {"fasta": "/a.fa"})), [])

    def test_types(self):
        self.assertIn("not_an_int", codes(validate.validate("rfd1", {
            "pdb": "/x.pdb", "contigs": "c", "num_designs": "ten"})))
        self.assertIn("not_a_number", codes(validate.validate("mpnn", {
            "pdb": "/x.pdb", "chains": "A", "temp": "warm"})))
        self.assertIn("not_a_choice", codes(validate.validate("rfd4", {
            "target": "/t.pdb", "mode": "hallucinate"})))
        self.assertIn("not_a_range", codes(validate.validate("rfd4", {
            "target": "/t.pdb", "binder_len": "60"})))
        self.assertIn("range_inverted", codes(validate.validate("rfd4", {
            "target": "/t.pdb", "binder_len": "120-50"})))

    def test_a_bool_that_is_not_true_or_false_is_caught(self):
        """Adapters compare str(value).lower() to 'true', so 'yes' and '1' mean false."""
        p = validate.validate("mpnn", {"pdb": "/x.pdb", "chains": "A", "soluble": "yes"})
        self.assertIn("not_a_bool", codes(p))

    def test_bounds(self):
        self.assertIn("too_large", codes(validate.validate("mpnn", {
            "pdb": "/x.pdb", "chains": "A", "temp": "5"})))
        self.assertIn("too_small", codes(validate.validate("rfd1", {
            "pdb": "/x.pdb", "contigs": "c", "num_designs": "0"})))

    def test_a_line_break_is_refused_everywhere(self):
        p = validate.validate("seqkit", {"args": "stats $IN\nrm -rf /"})
        self.assertIn("newline", codes(p))

    def test_dollar_in_free_form_args_is_fine_but_a_chain_is_flagged(self):
        self.assertEqual(codes(validate.validate("seqkit", {"args": "stats $IN > $OUT/s.txt"})), [])
        p = validate.validate("seqkit", {"args": "stats $IN; echo hi"})
        self.assertEqual(codes(p), ["shell_metacharacters"])
        self.assertEqual(validate.errors(p), [])                 # a warning, not a refusal

    def test_driver_and_unknown_tool(self):
        self.assertIn("driver", codes(validate.validate("optimize_mpnn", {})))
        self.assertIn("unknown_tool", codes(validate.validate("nope", {})))


if __name__ == "__main__":
    unittest.main()

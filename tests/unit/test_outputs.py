"""Tests for plain/outputs.py and plain/metrics.py.

The fixtures are the real output shapes this toolbox produces: `find -printf` as the listing script
asks for it, and a ProteinMPNN FASTA header as `mpnn` actually wrote one (taken from job 62110609).
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import api, metrics, outputs                                  # noqa: E402
from plain.transport import FakeTransport, ReadOnlyTransport             # noqa: E402

PROF = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
BASE = PROF["runs"]["base_dir"]
RUN = "20261118_214153_mpnn_uitest"
OUT = "%s/%s/out" % (BASE, RUN)

LISTING = ("F|4096|1763500000.1|{o}/seqs/tnf.fa\n"
           "F|120000|1763500001.2|{o}/structures/design_0.pdb\n"
           "F|512|1763500002.3|{o}/scores/summary.csv\n"
           "N|3\n").format(o=OUT)

# One real ProteinMPNN record pair: the input sequence (no sample=) and one design.
FASTA = (">tnf_chainA, score=1.9317, global_score=1.9317, fixed_chains=[], designed_chains=['A'], "
         "model_name=v_48_020, seed=37\n"
         "HHMRTPSDKPVAHVVANPQAEGQLQWLNRRANALLANGVELRDNQ\n"
         ">T=0.2, sample=1, score=1.1838, global_score=1.1838, seq_recovery=0.3421\n"
         "PEPGDRARARLFIDKNAPGKWVLEAGREGGLLGKGVELVDNEIVI\n")


class ListingTests(unittest.TestCase):
    def setUp(self):
        self.t = FakeTransport({"find": LISTING})
        self.ro = ReadOnlyTransport(self.t)

    def test_the_listing_script_survives_the_read_only_transport(self):
        outputs.listing(PROF, self.ro, RUN)
        cmd, stdin = self.t.calls[0]
        self.assertEqual(cmd, "bash -s")
        self.assertNotIn(">", stdin.replace("2>/dev/null", ""))

    def test_files_come_back_relative_with_sizes_and_kinds(self):
        j = outputs.listing(PROF, self.ro, RUN)
        self.assertEqual([f["path"] for f in j["files"]],
                         ["scores/summary.csv", "seqs/tnf.fa", "structures/design_0.pdb"])
        self.assertEqual(j["total_bytes"], 4096 + 120000 + 512)
        self.assertEqual({f["path"]: f["kind"] for f in j["files"]},
                         {"seqs/tnf.fa": "sequence", "structures/design_0.pdb": "structure",
                          "scores/summary.csv": "metrics"})
        self.assertFalse(j["truncated"])

    def test_a_run_with_no_out_directory_is_not_an_error(self):
        self.t.responses = {"find": "NODIR\n"}
        j = outputs.listing(PROF, self.ro, RUN)
        self.assertEqual((j["exists"], j["files"]), (False, []))

    def test_more_files_than_the_limit_is_reported_as_truncated(self):
        self.t.responses = {"find": LISTING.replace("N|3", "N|9000")}
        self.assertTrue(outputs.listing(PROF, self.ro, RUN)["truncated"])

    def test_a_bad_run_id_never_reaches_the_cluster(self):
        with self.assertRaises(api.ApiError):
            outputs.listing(PROF, self.ro, "../../etc")
        self.assertEqual(self.t.calls, [])

    def test_classify_knows_what_this_toolbox_writes(self):
        for name, kind in (("x.pdb", "structure"), ("x.cif", "structure"), ("x_model.cif.gz", "structure"),
                           ("x.fa", "sequence"), ("x.a3m", "sequence"), ("x.json", "metrics"),
                           ("x.csv", "metrics"), ("slurm_1.log", "log"), ("x.pkl", "other")):
            self.assertEqual(outputs.classify(name), kind, name)


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.t = ReadOnlyTransport(FakeTransport({"find": LISTING}))
        self.known = outputs.listing(PROF, self.t, RUN)["files"]
        self.f = outputs.FakeFetcher()
        self.dest = Path(tempfile.mkdtemp()) / RUN

    def test_only_what_was_chosen_is_downloaded_keeping_its_layout(self):
        r = outputs.fetch(PROF, RUN, self.known, ["seqs/tnf.fa"], self.f, dest=self.dest)
        self.assertEqual([g["path"] for g in r["fetched"]], ["seqs/tnf.fa"])
        self.assertTrue((self.dest / "seqs" / "tnf.fa").is_file())
        self.assertEqual(len(self.f.calls), 1)
        self.assertEqual(self.f.calls[0][0], OUT + "/seqs/tnf.fa")

    def test_a_path_that_is_not_in_the_listing_is_refused(self):
        """The page sends these back; an unchecked path is a request to read any file this account
        can read, which is not what a download button is."""
        for bad in ("../../../etc/passwd", "/etc/passwd", "seqs/../../job.sbatch", "nope.fa"):
            with self.assertRaises(api.ApiError, msg=bad) as cm:
                outputs.fetch(PROF, RUN, self.known, [bad], self.f, dest=self.dest)
            self.assertEqual(cm.exception.code, "unknown_path")
        self.assertEqual(self.f.calls, [])

    def test_nothing_chosen_is_refused_rather_than_downloading_everything(self):
        with self.assertRaises(api.ApiError) as cm:
            outputs.fetch(PROF, RUN, self.known, [], self.f, dest=self.dest)
        self.assertEqual(cm.exception.code, "nothing_chosen")

    def test_a_big_download_asks_first_and_proceeds_when_told(self):
        big = [{"path": "huge.cif", "remote": OUT + "/huge.cif", "bytes": 500 * 1024 * 1024,
                "kind": "structure"}]
        with self.assertRaises(api.ApiError) as cm:
            outputs.fetch(PROF, RUN, big, ["huge.cif"], self.f, dest=self.dest)
        self.assertEqual(cm.exception.code, "too_big")
        self.assertIn("500.0 MB", cm.exception.message)
        self.assertEqual(self.f.calls, [])
        r = outputs.fetch(PROF, RUN, big, ["huge.cif"], self.f, allow_big=True, dest=self.dest)
        self.assertEqual(len(r["fetched"]), 1)

    def test_one_failed_file_does_not_lose_the_others(self):
        ok = outputs.FakeFetcher()
        r = outputs.fetch(PROF, RUN, self.known, ["seqs/tnf.fa", "scores/summary.csv"], ok, dest=self.dest)
        self.assertEqual(len(r["fetched"]), 2)
        bad = outputs.FakeFetcher(fail=True)
        r2 = outputs.fetch(PROF, RUN, self.known, ["seqs/tnf.fa"], bad, dest=self.dest)
        self.assertEqual((r2["fetched"], len(r2["failed"])), ([], 1))

    def test_the_size_is_known_before_anything_is_downloaded(self):
        chosen, total = outputs.plan_fetch(self.known, ["seqs/tnf.fa", "structures/design_0.pdb"])
        self.assertEqual(total, 124096)
        self.assertEqual(len(chosen), 2)


class MetricsTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        (self.d / "seqs").mkdir()
        (self.d / "seqs" / "tnf.fa").write_text(FASTA, encoding="utf-8")

    def test_mpnn_rows_carry_the_header_numbers_and_the_histidine_count(self):
        rows = metrics.mpnn_rows(str(self.d / "seqs" / "tnf.fa"))
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0]["his"], rows[0]["length"]), (3, 45))   # HH at the start, one in VAHVV
        self.assertEqual(rows[1]["his"], 0)
        self.assertAlmostEqual(rows[1]["score"], 1.1838)
        self.assertAlmostEqual(rows[1]["seq_recovery"], 0.3421)
        self.assertAlmostEqual(rows[0]["his_pct"], 6.67, places=2)

    def test_the_input_record_is_kept_and_flagged_not_silently_dropped(self):
        """Record 0 is the backbone's own sequence, and seq_recovery is measured against it."""
        rows = metrics.mpnn_rows(str(self.d / "seqs" / "tnf.fa"))
        self.assertTrue(rows[0]["input"])
        self.assertFalse(rows[1]["input"])

    def test_histidine_is_always_a_column(self):
        self.assertIn("his", metrics.columns([]))
        self.assertIn("his", metrics.collect(self.d)["columns"])

    def test_af3_summary_keeps_a_monomer_iptm_as_none(self):
        p = self.d / "x_summary_confidences.json"
        p.write_text(json.dumps({"iptm": None, "ptm": 0.81, "ranking_score": 0.77}), encoding="utf-8")
        row = metrics.af3_rows(str(p))[0]
        self.assertIsNone(row["iptm"], "0 would rank a monomer above a complex")
        self.assertAlmostEqual(row["ptm"], 0.81)

    def test_unreadable_or_unknown_files_are_counted_not_guessed_at(self):
        (self.d / "weights.pkl").write_bytes(b"\x80\x04\x95")
        (self.d / "broken_summary_confidences.json").write_text("{not json", encoding="utf-8")
        got = metrics.collect(self.d)
        self.assertEqual(len(got["sequences"]), 2)
        self.assertEqual(got["scored"], [])
        self.assertGreaterEqual(got["skipped"], 1)

    def test_collect_on_an_empty_folder_says_nothing_rather_than_failing(self):
        empty = Path(tempfile.mkdtemp())
        got = metrics.collect(empty)
        self.assertEqual((got["sequences"], got["scored"], got["tables"]), ([], [], []))


if __name__ == "__main__":
    unittest.main()

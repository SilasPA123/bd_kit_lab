"""The filter stages: the half of a pipeline that decides what survives.

These four scripts are the only code in this kit that THROWS WORK AWAY, which makes their failure
mode different from every other stage's. A generator that misbehaves produces bad designs and you
see them. A filter that misbehaves produces a short, confident list, and the designs it dropped are
not there to look at. So what is pinned here is mostly the asymmetry:

- a threshold that is off must keep everything, never silently keep nothing;
- a number that is ABSENT must never be read as zero (a monomer has no ipTM, and 0.0 would fail a
  gate it was never asked to pass);
- a hotspot residue that is not in the file is reported, not counted as a miss, and when NONE of
  them is in the file the stage refuses to judge instead of dropping everything;
- the seed-*/ copies AF3 writes of the same prediction must not be counted again, because in
  pipeline_bdark a glob that reached into them re-admitted designs an earlier stage had rejected;
- record 0 of a ProteinMPNN FASTA is the native sequence, and every input builder in this lab drops
  it, so a sequence filter that writes only its survivors loses the first one of every file. That is
  tested as a round trip through the real input builder rather than by reading the file.

Nothing here touches a cluster: the scripts are stdlib and run in-process with argv patched.

    python -m unittest discover -s tests/unit -v
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import combine_targets                                                  # noqa: E402
import filter_backbones                                                 # noqa: E402
import filter_seqs                                                      # noqa: E402
import filter_structures                                                # noqa: E402
from plain.inputs import from_mpnn_fasta                                # noqa: E402


def run(mod, *args):
    """Run one filter script's main() with argv, returning its exit code."""
    with mock.patch.object(sys, "argv", [mod.__name__] + [str(a) for a in args]):
        return mod.main()


def run_text(mod, *args):
    """Same, but returns (rc, stdout, stderr). The diagnosis IS the product in some of these."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = run(mod, *args)
    return rc, out.getvalue(), err.getvalue()


def pdb(path, target_xyz, binder_xyz, target_first=400, binder_first=1):
    """A two-chain PDB: chain A the target, chain B the binder, CA atoms only.

    Written by column, the same way `_structio.read_pdb_atoms` reads it back, because a PDB written
    with str.format and read by column is exactly the pair that drifts.
    """
    lines, serial = [], 1
    for chain, start, coords in (("A", target_first, target_xyz), ("B", binder_first, binder_xyz)):
        for i, (x, y, z) in enumerate(coords):
            lines.append("ATOM  %5d  CA  ALA %s%4d    %8.3f%8.3f%8.3f  1.00  0.00           C"
                         % (serial, chain, start + i, x, y, z))
            serial += 1
    Path(path).write_text("\n".join(lines) + "\nEND\n", newline="\n")


def cif(path, iptm=None, ptm=None, plddt_by_chain=(("A", 90.0), ("B", 80.0)), summary=None):
    """A predicted structure carrying the `_ma_qa_metric*` loops AF3 and the ESMFold2 driver write."""
    out = ["data_test", "loop_", "_ma_qa_metric.id", "_ma_qa_metric.name", "_ma_qa_metric.mode",
           "1 pLDDT local"]
    gl = []
    if iptm is not None:
        out.append("2 ipTM global")
        gl.append((2, iptm))
    if ptm is not None:
        out.append("3 pTM global")
        gl.append((3, ptm))
    out.append("#")
    if gl:
        out += ["loop_", "_ma_qa_metric_global.ordinal_id", "_ma_qa_metric_global.metric_id",
                "_ma_qa_metric_global.metric_value"]
        out += ["%d %d %.3f" % (n + 1, mid, val) for n, (mid, val) in enumerate(gl)]
        out.append("#")
    out += ["loop_", "_ma_qa_metric_local.label_asym_id", "_ma_qa_metric_local.label_seq_id",
            "_ma_qa_metric_local.metric_id", "_ma_qa_metric_local.metric_value"]
    for n, (chain, val) in enumerate(plddt_by_chain):
        out.append("%s %d 1 %.2f" % (chain, n + 1, val))
    out.append("#")
    # Real coordinates too, so the file is a structure and not only a metric table: two chains,
    # four residues, the binder 4 A from the target. `filter_backbones` reads these same files.
    out += ["loop_", "_atom_site.group_PDB", "_atom_site.id", "_atom_site.label_atom_id",
            "_atom_site.label_comp_id", "_atom_site.auth_asym_id", "_atom_site.auth_seq_id",
            "_atom_site.Cartn_x", "_atom_site.Cartn_y", "_atom_site.Cartn_z",
            "ATOM 1 CA ALA A 400 0.0 0.0 0.0", "ATOM 2 CA ALA A 401 5.0 0.0 0.0",
            "ATOM 3 CA ALA B 1 0.0 0.0 4.0", "ATOM 4 CA ALA B 2 0.0 0.0 9.0", "#"]
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(out) + "\n", newline="\n")
    if summary is not None:
        stem = p.name.replace("_model.cif", "")
        (p.parent / (stem + "_summary_confidences.json")).write_text(json.dumps(summary))


def fasta(path, records):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("".join(">%s\n%s\n" % r for r in records), newline="\n")


def tsv(out_dir, name="report.tsv"):
    """The report as a list of dicts, which is how the console will read it."""
    rows = (Path(out_dir) / name).read_text().splitlines()
    head = rows[0].split("\t")
    return [dict(zip(head, r.split("\t"))) for r in rows[1:]]


class Backbones(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.inp = self.d / "in"
        self.out = self.d / "out"
        self.inp.mkdir()
        # hit: binder CA 4 A from target residue 400. miss: 30 A away. One hotspot is absent (A999).
        pdb(self.inp / "hit.pdb", [(0, 0, 0), (5, 0, 0)], [(0, 0, 4.0), (0, 0, 9.0)])
        pdb(self.inp / "miss.pdb", [(0, 0, 0), (5, 0, 0)], [(0, 0, 30.0), (0, 0, 35.0)])

    def test_a_backbone_that_touches_the_hotspot_is_kept_and_one_that_misses_is_not(self):
        rc = run(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                 "--hotspots", "A400", "--cutoff", "6.0")
        self.assertEqual(rc, 0)
        self.assertEqual([p.name for p in sorted((self.out / "keep").glob("*.pdb"))], ["hit.pdb"])
        rows = {r["file"]: r for r in tsv(self.out)}
        self.assertEqual(rows["hit.pdb"]["keep"], "True")
        self.assertEqual(rows["miss.pdb"]["keep"], "False")
        self.assertIn("contacts 0 of the 1 hotspots", rows["miss.pdb"]["why"])
        self.assertEqual(rows["hit.pdb"]["min_dist"], "4.00")

    def test_any_one_hotspot_is_enough_by_default(self):
        """opt_v2's rule: de novo binders commonly bridge one or two anchors, so requiring every
        hotspot at once rejects designs that are doing exactly what was asked."""
        rc = run(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                 "--hotspots", "A400,A401")           # 401 is 5 A along the target, not contacted
        self.assertEqual(rc, 0)
        self.assertTrue((self.out / "keep" / "hit.pdb").is_file())

    def test_requiring_both_hotspots_rejects_the_same_file(self):
        rc = run(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                 "--hotspots", "A400,A401", "--min-hotspots", "2", "--fail-if-empty")
        self.assertEqual(rc, 1, "nothing passes, and a stage was waiting, so the chain stops")
        self.assertFalse(list((self.out / "keep").glob("*.pdb")))

    def test_a_real_miss_says_how_close_the_best_one_came(self):
        """The advice has to point at the right suspect. When the hotspots were found and measured,
        the numbering is the one part known to be fine, and what decides the next move is the margin:
        a live run missed by 7.17 A against a 6.0 A cutoff, which is a sampling problem and not a
        threshold one. Reading that off report.tsv by hand is a step the stage can take itself."""
        rc, _, err = run_text(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                              "--hotspots", "A400,A401", "--min-hotspots", "2", "--fail-if-empty")
        self.assertEqual(rc, 1)
        self.assertIn("closest any of them came: 4.00 A against a 6.0 A cutoff", err)
        self.assertNotIn("numbering", err, "which is not the suspect once they were measured")

    def test_a_hotspot_absent_from_the_file_is_reported_and_not_a_failure(self):
        rc = run(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                 "--hotspots", "A400,A999")
        self.assertEqual(rc, 0)
        row = {r["file"]: r for r in tsv(self.out)}["hit.pdb"]
        self.assertEqual(row["missing"], "1")
        self.assertIn("A999:absent", row["distances"])
        self.assertEqual(row["keep"], "True")

    def test_with_no_hotspots_nothing_is_rejected(self):
        """A filter whose threshold is off must pass everything through, not nothing. The opposite
        default would turn an unconfigured stage into a silent dead end."""
        rc = run(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out)
        self.assertEqual(rc, 0)
        self.assertEqual(len(list((self.out / "keep").glob("*.pdb"))), 2)

    def test_the_wrong_chain_letter_is_said_out_loud(self):
        rc = run(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                 "--hotspots", "A400", "--binder-chain", "C")
        self.assertEqual(rc, 1)
        row = {r["file"]: r for r in tsv(self.out)}["hit.pdb"]
        self.assertIn("no CA atoms", row["why"])
        self.assertIn("A,B", row["why"], "it names the chains the file does have")

    def test_max_keep_takes_the_closest_and_says_why_the_rest_went(self):
        pdb(self.inp / "near.pdb", [(0, 0, 0)], [(0, 0, 2.0)])
        rc = run(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                 "--hotspots", "A400", "--max-keep", "1")
        self.assertEqual(rc, 0)
        self.assertEqual([p.name for p in (self.out / "keep").glob("*.pdb")], ["near.pdb"])
        row = {r["file"]: r for r in tsv(self.out)}["hit.pdb"]
        self.assertIn("outside the best 1", row["why"])

    def test_an_anchor_that_is_not_at_the_interface_fails(self):
        rc = run(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                 "--hotspots", "A400", "--anchors", "B2", "--fail-if-empty")   # B2 is 9 A out
        self.assertEqual(rc, 1)
        row = {r["file"]: r for r in tsv(self.out)}["hit.pdb"]
        self.assertIn("anchor residues not at the interface", row["why"])

    def test_an_empty_input_directory_is_an_error_not_an_empty_pass(self):
        (self.d / "empty").mkdir()
        self.assertEqual(run(filter_backbones, "--in-dir", self.d / "empty", "--out-dir", self.out), 1)

    def test_a_cif_backbone_is_read_too(self):
        cif(self.inp / "fromcif.cif")
        rc = run(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out)
        self.assertEqual(rc, 0)
        self.assertIn("fromcif.cif", [p.name for p in (self.out / "keep").iterdir()])


class HotspotNumbering(unittest.TestCase):
    """The numbering the hotspots are written in is not the one the measurement happens in.

    Found on a live chain, not here: rfd3 -> filter_backbones dropped its only backbone with
    "contacts 0 of the 0 hotspots within 6.0 A, needs 1". The brief said A522,A529,A536, which are
    residues of lov2_5djt_chaina.pdb (numbered 403-546). RFD3 hands the target back as auth_seq_id
    1..144 whatever the contig said, and the converter faithfully keeps what it is given, so the
    filter was asked about residues that exist in the target file and in nothing downstream of it.

    Two things are pinned. The mapping, which goes by POSITION and is checked against the chain's
    own length rather than assumed, because a guessed offset measures the wrong residues and still
    writes a report that looks like a real one. And the refusal: a question asked in the wrong frame
    is not a verdict about a binder, and "0 of the 0" read like one.
    """

    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.inp = self.d / "in"
        self.out = self.d / "out"
        self.inp.mkdir()
        # The generator's output: the target renumbered from 1, three residues along x, the binder
        # 4 A above the first one. In the brief's numbering that first residue is A403.
        pdb(self.inp / "RFD_0.pdb", [(0, 0, 0), (5, 0, 0), (10, 0, 0)], [(0, 0, 4.0)],
            target_first=1)

    def test_hotspots_in_the_target_files_numbering_are_mapped_onto_a_renumbered_output(self):
        rc, out, _ = run_text(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                              "--hotspots", "A403", "--target-span", "403-405")
        self.assertEqual(rc, 0, out)
        self.assertTrue((self.out / "keep" / "RFD_0.pdb").is_file())
        row = {r["file"]: r for r in tsv(self.out)}["RFD_0.pdb"]
        self.assertEqual(row["min_dist"], "4.00")
        self.assertIn("A403:4.00", row["distances"],
                      "the report speaks the brief's numbering, which is the one you can look up")
        self.assertIn("mapped by position", out, "a silent mapping is the thing to avoid")
        self.assertIn("A403 -> A1", out)

    def test_the_mapping_still_discriminates(self):
        """It would be no use if it mapped everything onto a contact. A404 is the second residue,
        6.4 A from the binder, so it is outside a 6.0 A cutoff."""
        rc = run(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                 "--hotspots", "A404", "--target-span", "403-405", "--fail-if-empty")
        self.assertEqual(rc, 1)
        row = {r["file"]: r for r in tsv(self.out)}["RFD_0.pdb"]
        self.assertEqual(row["present"], "1", "the residue exists, it is just not contacted")
        self.assertIn("contacts 0 of the 1 hotspots present", row["why"])

    def test_hotspots_that_exist_nowhere_stop_the_stage_with_their_own_diagnosis(self):
        """The live failure. What matters is that it does NOT come out as a verdict about the
        design: no backbone is judged, the message names both numberings, and it says what to do."""
        rc, _, err = run_text(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                              "--hotspots", "A522,A529,A536")
        self.assertEqual(rc, 1)
        self.assertIn("none of the hotspots exists in these structures", err)
        self.assertIn("A522, A529, A536", err, "it names what it was asked for")
        self.assertIn("1-3", err, "and what the file actually has")
        self.assertIn("--target-span", err, "and what to do about it")
        row = {r["file"]: r for r in tsv(self.out)}["RFD_0.pdb"]
        self.assertNotIn("contacts 0 of the 0", row["why"],
                         "the old message read like the binder had missed")
        self.assertIn("nothing to measure", row["why"])

    def test_a_span_whose_length_does_not_match_the_chain_is_not_guessed_at(self):
        """If the count is wrong then the n-th residue of the span is not the n-th residue here, so
        there is no mapping to be had and taking the numbers as they are is the honest fallback."""
        rc, out, err = run_text(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                                "--hotspots", "A403", "--target-span", "403-546")
        self.assertEqual(rc, 1, "A403 is not in a chain numbered 1-3, so nothing is measurable")
        self.assertIn("not mapped", out)
        self.assertIn("chain length does not match the span", err)

    def test_a_target_that_kept_its_numbering_is_left_alone(self):
        """The other generator behaviour, and the reason the mapping is by position rather than by
        an offset: when the output already speaks the brief's numbering there is nothing to do."""
        pdb(self.inp / "kept.pdb", [(0, 0, 0), (5, 0, 0)], [(0, 0, 4.0)], target_first=403)
        (self.inp / "RFD_0.pdb").unlink()
        rc, out, _ = run_text(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                              "--hotspots", "A403", "--target-span", "403-404")
        self.assertEqual(rc, 0)
        self.assertNotIn("mapped by position", out)
        self.assertIn("A403:4.00", {r["file"]: r for r in tsv(self.out)}["kept.pdb"]["distances"])

    def test_a_span_that_is_not_a_range_is_refused_before_anything_runs(self):
        with self.assertRaises(SystemExit):
            run(filter_backbones, "--in-dir", self.inp, "--out-dir", self.out,
                "--hotspots", "A403", "--target-span", "403")


class PlddtScale(unittest.TestCase):
    """One metric, two units, nothing in the file to tell them apart.

    AF3 writes per-residue pLDDT as 69.71, 91.96, 97.29 and this kit's ESMFold2 driver writes
    0.5655, 0.5709, 0.6327. Both tag it `_ma_qa_metric.type pLDDT`. So `--min-plddt 70` kept the
    good ones after AF3 and would have kept NOTHING after ESMFold2, with no error and a confident
    short list, and the `plain_funnel` preset gates on pLDDT immediately after its ESMFold2 screen,
    so the funnel would have ended there every time. Found by reading the two real files side by
    side on 2026-11-20, after a live chain whose last stage was deliberately report-only.
    """

    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.inp = self.d / "in"
        self.out = self.d / "out"

    def test_the_same_structure_in_either_unit_gets_the_same_number_and_the_same_verdict(self):
        cif(self.inp / "esm_model.cif", iptm=0.29, plddt_by_chain=(("B", 0.72),))
        cif(self.inp / "af3_model.cif", iptm=0.85, plddt_by_chain=(("B", 72.0),))
        rc, out, _ = run_text(filter_structures, "--in-dir", self.inp, "--out-dir", self.out,
                              "--designed-chains", "B", "--min-plddt", "70")
        self.assertEqual(rc, 0)
        rows = {r["file"]: r for r in tsv(self.out)}
        self.assertEqual(rows["esm_model.cif"]["plddt"], rows["af3_model.cif"]["plddt"],
                         "0.72 and 72.0 are the same confidence written two ways")
        self.assertEqual(rows["esm_model.cif"]["keep"], "True", "and both clear a floor of 70")
        self.assertEqual(rows["af3_model.cif"]["keep"], "True")
        self.assertIn("pLDDT scale:", out, "and the conversion is said out loud, not assumed")

    def test_keeping_nothing_is_not_a_failure_on_its_own(self):
        """filter_structures as the LAST stage of a funnel: this is opt_v2's own ending. The report
        is written either way, which is the evidence; the exit code only says whether something
        downstream has to be stopped."""
        cif(self.inp / "weak_model.cif", iptm=0.29, plddt_by_chain=(("B", 0.58),))
        rc, out, _ = run_text(filter_structures, "--in-dir", self.inp, "--out-dir", self.out,
                              "--designed-chains", "B", "--min-plddt", "70")
        self.assertEqual(rc, 0)
        self.assertIn("NOTE", out)
        self.assertTrue((self.out / "report.tsv").is_file(), "the evidence is written regardless")

    def test_the_conversion_is_not_a_free_pass(self):
        """The risk of rescaling is that it turns a gate into a formality. 0.58 is 58, which is
        under 70, and it has to still fail."""
        cif(self.inp / "weak_model.cif", iptm=0.29, plddt_by_chain=(("B", 0.58),))
        rc = run(filter_structures, "--in-dir", self.inp, "--out-dir", self.out,
                 "--designed-chains", "B", "--min-plddt", "70", "--fail-if-empty")
        self.assertEqual(rc, 1, "nothing passes")
        row = {r["file"]: r for r in tsv(self.out)}["weak_model.cif"]
        self.assertEqual(row["plddt"], "58.0000")
        self.assertIn("under 70", row["why"])

    def test_a_structure_already_on_af3s_scale_is_left_exactly_alone(self):
        cif(self.inp / "af3_model.cif", iptm=0.85, plddt_by_chain=(("B", 91.96),))
        rc, out, _ = run_text(filter_structures, "--in-dir", self.inp, "--out-dir", self.out,
                              "--designed-chains", "B")
        self.assertEqual(rc, 0)
        self.assertEqual({r["file"]: r for r in tsv(self.out)}["af3_model.cif"]["plddt"], "91.9600")
        self.assertNotIn("pLDDT scale:", out, "there was nothing to convert, so nothing is claimed")


class Sequences(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.inp = self.d / "seqs"
        self.out = self.d / "out"
        fasta(self.inp / "bb1.fa", [
            ("bb1, score=1.0, global_score=1.0", "MKLVNA"),                     # native, no sample=
            ("bb1, id=1, T=0.2, sample=1, score=0.9, global_score=0.90", "MKLVNQ"),
            ("bb1, id=2, T=0.2, sample=2, score=0.5, global_score=0.50", "MKLVNW"),
            ("bb1, id=3, T=0.2, sample=3, score=0.7, global_score=0.70", "AAAAAA"),
        ])
        fasta(self.inp / "bb2.fa", [
            ("bb2, score=1.0, global_score=1.0", "MKLVNA"),
            ("bb2, id=1, T=0.2, sample=1, score=0.8, global_score=0.80", "MKLVNY"),
        ])

    def test_the_best_global_score_per_backbone_is_the_one_that_is_kept(self):
        rc = run(filter_seqs, "--in-dir", self.inp, "--out-dir", self.out, "--best-per-backbone", "1")
        self.assertEqual(rc, 0)
        kept = filter_seqs.read_fasta(self.out / "seqs" / "bb1.fa")
        self.assertEqual([s for _h, s in kept], ["MKLVNA", "MKLVNW"],
                         "record 0 is the native, record 1 the best design (global_score 0.50)")

    def test_a_design_over_the_composition_limit_is_dropped_whatever_its_score(self):
        """The all-alanine design has a better score than one of the others, which is the point:
        opt_v2's 47 to 51 percent alanine came out of a scorer that liked it."""
        run(filter_seqs, "--in-dir", self.inp, "--out-dir", self.out, "--best-per-backbone", "0",
            "--max-aa-pct", "40", "--aa", "A")
        rows = {(r["file"], r["design"]): r for r in tsv(self.out)}
        ala = rows[("bb1.fa", "3")]
        self.assertEqual(ala["keep"], "False")
        self.assertIn("100.0% A", ala["why"])
        self.assertEqual(rows[("bb1.fa", "1")]["keep"], "True")

    def test_record_zero_survives_as_the_native_so_the_input_builder_still_works(self):
        """A round trip through the REAL builder, because this is the invariant that breaks silently:
        `plain/inputs.py` drops record 0 unconditionally, so a file of survivors alone loses one."""
        run(filter_seqs, "--in-dir", self.inp, "--out-dir", self.out, "--best-per-backbone", "2")
        made = from_mpnn_fasta(self.out / "seqs" / "bb1.fa", self.d / "af3_in", ["B"])
        seqs = []
        for j in sorted(Path(self.d / "af3_in").rglob("*.json")):
            seqs.append(json.loads(j.read_text())["sequences"][0]["protein"]["sequence"])
        self.assertEqual(sorted(seqs), ["MKLVNQ", "MKLVNW"], made)
        self.assertNotIn("MKLVNA", seqs, "the native must not become a design")

    def test_a_file_whose_designs_all_fail_drops_out_entirely(self):
        fasta(self.inp / "bb3.fa", [("bb3, global_score=1.0", "MKLVNA"),
                                    ("bb3, sample=1, global_score=0.1", "AAAAAA")])
        rc = run(filter_seqs, "--in-dir", self.inp, "--out-dir", self.out, "--max-aa-pct", "40")
        self.assertEqual(rc, 0)
        self.assertFalse((self.out / "seqs" / "bb3.fa").exists())
        self.assertTrue((self.out / "seqs" / "bb1.fa").exists())

    def test_rejecting_everything_stops_the_chain(self):
        """Nothing to fold must be a non-zero exit WHEN A STAGE IS WAITING, so the predictor stage
        never starts on an empty directory and exits 0 having folded nothing. The chain passes
        --fail-if-empty for exactly that reason, and nothing else passes it."""
        rc = run(filter_seqs, "--in-dir", self.inp, "--out-dir", self.out, "--min-len", "100",
                 "--fail-if-empty")
        self.assertEqual(rc, 1)
        self.assertFalse(list((self.out / "seqs").glob("*.fa")))

    def test_rejecting_everything_is_a_RESULT_when_nothing_is_waiting(self):
        """The other half, and the live failure of 2026-11-22: opt_v2 ends on a gate, the gate kept
        0 of 1 at its own ipTM 0.70, and SLURM showed FAILED for the ordinary outcome of a funnel.
        A badge that lies about the ordinary case is a badge nobody reads."""
        rc, out, err = run_text(filter_seqs, "--in-dir", self.inp, "--out-dir", self.out,
                                "--min-len", "100")
        self.assertEqual(rc, 0, "nothing was waiting on it, so this is an answer, not a failure")
        self.assertIn("NOTE", out)
        self.assertIn("every sequence was rejected", out)
        self.assertNotIn("nothing to fold", out, "there is no next stage to have nothing to fold")
        self.assertEqual(err.strip(), "", "and it is not an error")

    def test_a_header_with_no_score_sorts_last_instead_of_first(self):
        """+inf, not 0.0: a malformed header that ranked best would take over the shortlist."""
        self.assertEqual(filter_seqs.score_of("x, sample=1"), float("inf"))
        self.assertLess(filter_seqs.score_of("x, global_score=0.5"), filter_seqs.score_of("x"))

    def test_the_output_keeps_proteinmpnns_own_layout(self):
        """One file per backbone, same name: that is why the stage after this needs no new code."""
        run(filter_seqs, "--in-dir", self.inp, "--out-dir", self.out)
        self.assertEqual(sorted(p.name for p in (self.out / "seqs").glob("*.fa")),
                         ["bb1.fa", "bb2.fa"])
        s = json.loads((self.out / "summary.json").read_text())
        self.assertEqual((s["backbones_in"], s["backbones_out"], s["kept"]), (2, 2, 2))


class Structures(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.inp = self.d / "pred"
        self.out = self.d / "out"
        cif(self.inp / "good" / "good_model.cif", iptm=0.85, ptm=0.8,
            plddt_by_chain=(("A", 95.0), ("B", 88.0)))
        cif(self.inp / "weak" / "weak_model.cif", iptm=0.35, ptm=0.6,
            plddt_by_chain=(("A", 95.0), ("B", 85.0)))
        cif(self.inp / "floppy" / "floppy_model.cif", iptm=0.90, ptm=0.8,
            plddt_by_chain=(("A", 95.0), ("B", 40.0)))

    def test_the_gate_keeps_what_passes_and_names_what_each_failure_was(self):
        rc = run(filter_structures, "--in-dir", self.inp, "--out-dir", self.out,
                 "--min-iptm", "0.7", "--min-plddt", "70", "--designed-chains", "B")
        self.assertEqual(rc, 0)
        rows = {r["file"]: r for r in tsv(self.out)}
        self.assertEqual(rows["good_model.cif"]["keep"], "True")
        self.assertIn("iptm 0.350 under 0.7", rows["weak_model.cif"]["why"])
        self.assertIn("plddt 40.000 under 70", rows["floppy_model.cif"]["why"])
        self.assertEqual([p.name for p in (self.out / "keep").glob("*.cif")], ["good_model.cif"])

    def test_the_mean_plddt_is_the_designed_chain_only(self):
        """Chain A is 95 and chain B is 40 in `floppy`. Averaging both would pass a 70 gate with a
        binder that is not folded, which is the whole point of the column."""
        run(filter_structures, "--in-dir", self.inp, "--out-dir", self.out,
            "--designed-chains", "B")
        row = {r["file"]: r for r in tsv(self.out)}["floppy_model.cif"]
        self.assertEqual(row["plddt"], "40.0000")

    def test_a_missing_iptm_is_not_a_zero(self):
        cif(self.inp / "mono" / "mono_model.cif", iptm=None, ptm=0.9)
        rc = run(filter_structures, "--in-dir", self.inp, "--out-dir", self.out, "--min-iptm", "0.7")
        self.assertEqual(rc, 0)
        row = {r["file"]: r for r in tsv(self.out)}["mono_model.cif"]
        self.assertEqual(row["iptm"], "")
        self.assertEqual(row["keep"], "False")
        self.assertIn("cannot be applied", row["why"],
                      "it must say the number is absent, not that the design was bad")

    def test_the_seed_copies_of_one_prediction_are_not_counted_again(self):
        cif(self.inp / "good" / "seed-1_sample-0" / "good_seed-1_sample-0_model.cif", iptm=0.85)
        run(filter_structures, "--in-dir", self.inp, "--out-dir", self.out)
        self.assertEqual(len(tsv(self.out)), 3, "the seed-*/ copy must not be a fourth row")

    def test_iptm_is_taken_from_the_json_sidecar_when_the_cif_does_not_carry_it(self):
        """Newer AF3 writes ipTM only in the sidecar. ESMFold2 writes no sidecar at all. Both have
        to work, which is why the parser reads the CIF first and then fills the gaps."""
        cif(self.inp / "side" / "side_model.cif", iptm=None, ptm=None,
            summary={"iptm": 0.77, "ptm": 0.7, "ranking_score": 0.9})
        run(filter_structures, "--in-dir", self.inp, "--out-dir", self.out, "--min-iptm", "0.7")
        row = {r["file"]: r for r in tsv(self.out)}["side_model.cif"]
        self.assertEqual(row["iptm"], "0.7700")
        self.assertEqual(row["keep"], "True")
        self.assertIn("json", row["source"])

    def test_the_survivors_inputs_are_re_emitted_for_a_second_predictor(self):
        ain = self.d / "af3_in"
        for name in ("good", "weak"):
            (ain / name).mkdir(parents=True)
            (ain / name / (name + ".json")).write_text(json.dumps({"name": name}))
        run(filter_structures, "--in-dir", self.inp, "--out-dir", self.out, "--inputs-dir", ain,
            "--min-iptm", "0.7")
        got = sorted(p.name for p in (self.out / "keep_inputs").rglob("*.json"))
        self.assertEqual(got, ["good.json"], "only the survivor's input travels on")
        s = json.loads((self.out / "summary.json").read_text())
        self.assertEqual(s["inputs_copied"], 1)

    def test_top_n_is_applied_after_the_gate_and_in_rank_order(self):
        run(filter_structures, "--in-dir", self.inp, "--out-dir", self.out, "--top-n", "1",
            "--rank-by", "iptm")
        rows = {r["file"]: r for r in tsv(self.out)}
        self.assertEqual(rows["floppy_model.cif"]["keep"], "True", "0.90 is the best ipTM")
        self.assertIn("outside the best 1", rows["good_model.cif"]["why"])

    def test_with_no_thresholds_everything_passes(self):
        rc = run(filter_structures, "--in-dir", self.inp, "--out-dir", self.out)
        self.assertEqual(rc, 0)
        self.assertEqual(len([r for r in tsv(self.out) if r["keep"] == "True"]), 3)

    def test_what_it_does_not_compute_is_recorded_rather_than_blank(self):
        run(filter_structures, "--in-dir", self.inp, "--out-dir", self.out)
        s = json.loads((self.out / "summary.json").read_text())
        self.assertEqual(s["not_computed"], ["ipsae", "pdockq", "rama_outlier"])


class AndGatePredictors(unittest.TestCase):
    """The AND-gate must refuse sides folded by different predictors.

    This is the cluster-side layer of that guard. `chain.normalise` and `pipeline.insertable` refuse
    it in the editor (tests/unit/test_links.py), but this script can be run by hand, and the layout
    it reads is real: every stage of a chain writes `plain.json` beside its `out/`, carrying `tool`.

    Why it matters: min(AF3 0.85, ESMFold2 0.29) is 0.29 whatever the targets are doing, so a mixed
    pair turns "weakest target" into "most pessimistic predictor" and the other side stops being
    measured at all.
    """

    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.out = self.d / "out"

    def side(self, name, tool, iptm):
        """One run directory in the kit's real shape: <run>/out plus <run>/plain.json."""
        run = self.d / name
        cif(run / "out" / "d1" / "d1_model.cif", iptm=iptm)
        if tool:
            (run / "plain.json").write_text(json.dumps({"tool": tool, "run_id": name}))
        return run / "out"

    def gate(self, a, b, *extra):
        return run_text(combine_targets, "--out-dir", self.out, "--dir", "primary=%s" % a,
                        "--dir", "secondary=%s" % b, "--min-weakest", "0.7", *extra)

    def test_two_different_predictors_are_refused_with_the_reason(self):
        rc, _out, err = self.gate(self.side("r1", "af3", 0.90),
                                  self.side("r2", "esmfold2", 0.29))
        self.assertEqual(rc, 1)
        self.assertIn("different predictors", err)
        self.assertIn("primary=af3", err)
        self.assertIn("secondary=esmfold2", err)
        self.assertIn("measures the predictor", err, "it says why, not just no")
        self.assertFalse((self.out / "combined.tsv").exists(),
                         "and it refuses before writing a ranking anyone could read")

    def test_the_same_predictor_on_both_sides_runs_and_says_which(self):
        rc, out, _err = self.gate(self.side("r1", "af3", 0.90), self.side("r2", "af3", 0.88))
        self.assertEqual(rc, 0)
        self.assertIn("predictor:    af3 on 2 of 2 sides", out)

    def test_it_can_be_done_on_purpose_and_then_says_the_number_is_not_a_comparison(self):
        rc, out, _err = self.gate(self.side("r1", "af3", 0.90),
                                  self.side("r2", "esmfold2", 0.29),
                                  "--allow-mixed-predictors")
        self.assertEqual(rc, 0, "passing nothing is a result here, not a failure: this stage is "
                                "terminal, so nothing downstream is starved by it")
        self.assertIn("0 pass the AND-gate", out, "and 0.29 is under the 0.7 floor")
        self.assertIn("WARNING: mixed predictors", out)
        self.assertIn("not a comparison between targets", out)

    def test_a_directory_with_no_plain_json_is_left_unchecked(self):
        """A hand-assembled directory is legitimate and carries no plain.json. An unknown side is
        not an excuse to guess, and not a reason to refuse either."""
        rc, out, _err = self.gate(self.side("r1", None, 0.90), self.side("r2", None, 0.88))
        self.assertEqual(rc, 0)
        self.assertNotIn("predictor:", out)
        self.assertNotIn("different predictors", out)

    def test_one_known_side_and_one_unknown_is_not_a_mismatch(self):
        rc, out, _err = self.gate(self.side("r1", "af3", 0.90), self.side("r2", None, 0.88))
        self.assertEqual(rc, 0)
        self.assertIn("af3 on 1 of 2 sides", out, "and it says how much it could actually check")


class AndGate(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.a, self.b = self.d / "pa", self.d / "pb"
        self.out = self.d / "out"
        cif(self.a / "d1" / "d1_model.cif", iptm=0.90)
        cif(self.b / "d1" / "d1_model.cif", iptm=0.88)
        cif(self.a / "d2" / "d2_model.cif", iptm=0.95)
        cif(self.b / "d2" / "d2_model.cif", iptm=0.20)
        cif(self.a / "d3" / "d3_model.cif", iptm=0.80)          # only on one side

    def rows(self):
        return {r["design"]: r for r in tsv(self.out, "combined.tsv")}

    def test_a_design_is_ranked_by_its_weakest_side(self):
        rc = run(combine_targets, "--out-dir", self.out, "--dir", "primary=%s" % self.a,
                 "--dir", "secondary=%s" % self.b, "--min-weakest", "0.7")
        self.assertEqual(rc, 0)
        r = self.rows()
        self.assertEqual(r["d1"]["weakest"], "0.8800")
        self.assertEqual(r["d1"]["keep"], "True")
        self.assertEqual(r["d2"]["weakest"], "0.2000")
        self.assertEqual(r["d2"]["keep"], "False",
                         "0.95 on one side cannot carry a design that fails the other")
        self.assertEqual(r["d2"]["weakest_side"], "secondary")

    def test_the_best_mean_would_have_chosen_differently(self):
        """d2 has the better mean (0.575 vs 0.89 for d1 is false, but the best SINGLE number is d2's
        0.95). Pinning this keeps someone from 'improving' the ranking into a mean later."""
        run(combine_targets, "--out-dir", self.out, "--dir", "primary=%s" % self.a,
            "--dir", "secondary=%s" % self.b)
        order = [r.split("\t")[0] for r in
                 (self.out / "combined.tsv").read_text().splitlines()[1:]]
        self.assertEqual(order[0], "d1", "the weakest-link ranking puts d1 first, not d2")

    def test_a_design_missing_on_one_side_is_incomplete_and_never_passes(self):
        run(combine_targets, "--out-dir", self.out, "--dir", "primary=%s" % self.a,
            "--dir", "secondary=%s" % self.b)
        r = self.rows()["d3"]
        self.assertEqual(r["keep"], "False")
        self.assertIn("no iptm for secondary", r["why"])
        self.assertEqual(r["weakest"], "")
        self.assertEqual(json.loads((self.out / "summary.json").read_text())["incomplete"], 1)

    def test_one_target_is_refused_because_that_is_not_a_gate(self):
        self.assertEqual(run(combine_targets, "--out-dir", self.out,
                             "--dir", "primary=%s" % self.a), 1)

    def test_passing_nothing_is_a_result_and_not_a_failure(self):
        """The stage after a combine is a person reading the table, so a hard gate that nothing
        clears still exits 0 and leaves the numbers behind."""
        rc = run(combine_targets, "--out-dir", self.out, "--dir", "primary=%s" % self.a,
                 "--dir", "secondary=%s" % self.b, "--min-weakest", "0.99")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads((self.out / "summary.json").read_text())["kept"], 0)
        self.assertTrue((self.out / "combined.tsv").is_file())

    def test_the_columns_are_named_after_the_targets(self):
        run(combine_targets, "--out-dir", self.out, "--dir", "primary=%s" % self.a,
            "--dir", "secondary=%s" % self.b)
        head = (self.out / "combined.tsv").read_text().splitlines()[0].split("\t")
        self.assertIn("iptm_primary", head)
        self.assertIn("iptm_secondary", head)


if __name__ == "__main__":
    unittest.main()

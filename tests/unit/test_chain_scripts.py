"""The two conversions a chained run needs on the cluster, tested here with no cluster.

`scripts/rfd3_to_pdb.py` and `scripts/make_af3_inputs.py` are the only code in a chain that is not
one of the tools: everything else is a path handed from one job to the next. They therefore carry
the whole risk of a funnel that runs, exits 0, and produces nonsense, and two of their rules are
exactly that kind of silent failure:

- which chain is the binder. Decided by size, never by the letter the generator used. If the two
  chains are the same size the script refuses, because designing sequences for the TARGET instead of
  the binder looks completely normal in every file afterwards.
- which sequence is the target. Read from the backbone the sequences were designed on, so a FASTA
  can never be paired with the wrong target.

    python -m unittest discover -s tests/unit -v
"""
import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import make_af3_inputs as mk                                             # noqa: E402
import rfd3_to_pdb as r2p                                               # noqa: E402

_HEADER = """data_test
#
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.type_symbol
_atom_site.label_atom_id
_atom_site.label_comp_id
_atom_site.label_asym_id
_atom_site.label_seq_id
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.auth_seq_id
_atom_site.auth_asym_id
_atom_site.pdbx_PDB_model_num
"""


def cif(chains, start=None):
    """An mmCIF with one `_atom_site` loop. `chains` is {chain_id: [residue names]}."""
    rows, n = [], 1
    for ch, names in chains.items():
        first = (start or {}).get(ch, 1)
        for i, comp in enumerate(names):
            for atom, elem in (("N", "N"), ("CA", "C"), ("C", "C"), ("O", "O")):
                rows.append("ATOM %d %s %s %s %s %d %.3f %.3f %.3f %d %s 1"
                            % (n, elem, atom, comp, ch, i + 1, n * 1.0, n * 2.0, n * 3.0,
                               first + i, ch))
                n += 1
    return _HEADER + "\n".join(rows) + "\n#\n"


TARGET = ["MET", "ALA", "GLY", "SER", "LYS", "TRP"]          # MAGSKW
BINDER = ["GLU", "LEU", "PHE"]                               # ELF


class ConvertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / "in"
        self.src.mkdir()
        self.out = self.tmp / "pdb"
        self.quiet = lambda m: None

    def _write(self, name, text, gz=False):
        p = self.src / name
        if gz:
            p.write_bytes(gzip.compress(text.encode()))
        else:
            p.write_text(text)
        return p

    def test_the_larger_chain_becomes_A_and_the_binder_B_renumbered_from_one(self):
        """rfd1's convention, which the rest of a funnel assumes: `-p chains=B` designs the binder."""
        self._write("x.cif", cif({"P": TARGET, "Q": BINDER}, start={"P": 310}))
        ok, skipped = r2p.convert_dir(self.src, self.out, log=self.quiet)
        self.assertEqual((ok, skipped), (1, 0))
        text = (self.out / "RFD_0.pdb").read_text()
        a = [L for L in text.splitlines() if L.startswith("ATOM") and L[21] == "A"]
        b = [L for L in text.splitlines() if L.startswith("ATOM") and L[21] == "B"]
        self.assertEqual(len(a), len(TARGET) * 4)
        self.assertEqual(len(b), len(BINDER) * 4)
        self.assertEqual(int(a[0][22:26]), 310, "the target keeps the numbering it came with")
        self.assertEqual(int(b[0][22:26]), 1, "the binder is renumbered from 1, as rfd1 writes it")

    def test_a_gzipped_cif_is_read_the_same_way(self):
        """RFD3 writes .cif.gz and RFD4 writes .cif; both have to enter the same funnel."""
        self._write("y.cif.gz", cif({"P": TARGET, "Q": BINDER}), gz=True)
        self.assertEqual(r2p.convert_dir(self.src, self.out, log=self.quiet), (1, 0))

    def test_two_chains_of_the_same_size_are_refused_rather_than_guessed(self):
        """Designing sequences for the target instead of the binder looks normal in every later file."""
        self._write("z.cif", cif({"P": TARGET, "Q": list(TARGET)}))
        self.assertEqual(r2p.convert_dir(self.src, self.out, log=self.quiet), (0, 1))

    def test_a_file_that_is_not_a_target_plus_a_binder_is_skipped(self):
        self._write("one.cif", cif({"P": TARGET}))
        self._write("three.cif", cif({"P": TARGET, "Q": BINDER, "R": BINDER}))
        self.assertEqual(r2p.convert_dir(self.src, self.out, log=self.quiet), (0, 2))

    def test_target_len_refuses_a_file_whose_target_is_the_wrong_size(self):
        """The check that catches a run pointed at the wrong target, before 450 of them go through."""
        self._write("x.cif", cif({"P": TARGET, "Q": BINDER}))
        self.assertEqual(r2p.convert_dir(self.src, self.out, target_len=194, log=self.quiet), (0, 1))
        self.assertEqual(r2p.convert_dir(self.src, self.out, target_len=len(TARGET), log=self.quiet),
                         (1, 0))


class InputTests(unittest.TestCase):
    """The FASTA to AF3 JSON step, including where the target sequence comes from."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.seqs = self.tmp / "seqs"
        self.seqs.mkdir()
        self.pdbs = self.tmp / "pdb"
        self.out = self.tmp / "af3_in"
        src = self.tmp / "in"
        src.mkdir()
        (src / "x.cif").write_text(cif({"P": TARGET, "Q": BINDER}, start={"P": 310}))
        r2p.convert_dir(src, self.pdbs, log=lambda m: None)
        (self.seqs / "RFD_0.fa").write_text(
            ">RFD_0, score=1.0, global_score=1.0, seed=0\n"
            "ELF\n"
            ">T=0.1, sample=1, score=0.9, global_score=0.9\n"
            "EEL\n"
            ">T=0.1, sample=2, score=0.8, global_score=0.8\n"
            "KKL\n")

    def test_the_target_sequence_comes_from_the_backbone_of_the_same_name(self):
        n = mk.build(self.seqs, self.out, ["B"], pdb_dir=self.pdbs, target_chain="A")
        self.assertEqual(n, 2, "record 0 is the native sequence, not a design")
        j = json.loads((self.out / "RFD_0" / "RFD_0_seq1.json").read_text())
        chains = {s["protein"]["id"]: s["protein"] for s in j["sequences"]}
        self.assertEqual(chains["A"]["sequence"], "MAGSKW", "the target, read out of the backbone")
        self.assertEqual(chains["B"]["sequence"], "EEL", "the first designed sequence")

    def test_only_the_designed_chain_gets_the_empty_msa_fields(self):
        """AF3 needs them on the design and must build an MSA for the target. Nothing warns you."""
        mk.build(self.seqs, self.out, ["B"], pdb_dir=self.pdbs, target_chain="A")
        j = json.loads((self.out / "RFD_0" / "RFD_0_seq1.json").read_text())
        chains = {s["protein"]["id"]: s["protein"] for s in j["sequences"]}
        self.assertEqual(chains["B"].get("unpairedMsa"), "")
        self.assertEqual(chains["B"].get("templates"), [])
        self.assertNotIn("unpairedMsa", chains["A"])

    def test_a_missing_backbone_is_an_error_and_not_a_monomer(self):
        """Silently dropping the target would predict the binder alone and still look like a result."""
        (self.seqs / "other.fa").write_text(">a\nE\n>b\nL\n")
        with self.assertRaises(SystemExit):
            mk.build(self.seqs, self.out, ["B"], pdb_dir=self.pdbs, target_chain="A")

    def test_the_design_chain_cannot_be_the_target_chain(self):
        with self.assertRaises(SystemExit):
            mk.build(self.seqs, self.out, ["A"], pdb_dir=self.pdbs, target_chain="A")

    def test_a_target_fasta_still_works_where_there_is_no_backbone(self):
        tfa = self.tmp / "t.fa"
        tfa.write_text(">target\nMAGSKW\n")
        n = mk.build(self.seqs, self.out, ["B"], target_seq="MAGSKW")
        self.assertEqual(n, 2)
        j = json.loads((self.out / "RFD_0" / "RFD_0_seq2.json").read_text())
        self.assertEqual({s["protein"]["id"] for s in j["sequences"]}, {"A", "B"})

    def test_an_empty_sequence_directory_says_so_instead_of_writing_nothing(self):
        with self.assertRaises(SystemExit):
            mk.build(self.tmp / "nothing", self.out, ["B"], target_seq="MAGSKW")


class SharedCodeTests(unittest.TestCase):
    """The JSON itself is built by plain/inputs.py, here and in `launch.py make-inputs`."""

    def test_the_cluster_script_uses_the_same_builder_as_the_local_command(self):
        from plain import inputs
        self.assertIs(mk.af3_json, inputs.af3_json)
        self.assertIs(mk.read_fasta, inputs.read_fasta)

    def test_push_sends_that_module_to_the_cluster_as_the_fallback_import(self):
        """On the cluster the import is `from _inputs import ...`, and nothing else puts it there."""
        src = (ROOT / "launch.py").read_text(encoding="utf-8")
        self.assertIn("scripts/_inputs.py", src,
                      "launch.py push must copy plain/inputs.py next to the scripts")
        self.assertIn("from _inputs import", (ROOT / "scripts" / "make_af3_inputs.py").read_text())


if __name__ == "__main__":
    unittest.main()

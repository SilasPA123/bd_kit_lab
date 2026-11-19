"""Reading a structure for the hotspot picker. No cluster: the remote path goes through FakeTransport."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import structure                                            # noqa: E402
from plain.transport import FakeTransport, ReadOnlyTransport           # noqa: E402

TINY = str(ROOT / "tests" / "tiny.pdb")

CIF = """data_test
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.label_atom_id
_atom_site.label_comp_id
_atom_site.auth_asym_id
_atom_site.auth_seq_id
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.pdbx_PDB_model_num
ATOM 1 N   MET A 1 1.0 2.0 3.0 1
ATOM 2 CA  MET A 1 2.0 2.0 3.0 1
ATOM 3 N   LYS A 2 5.0 2.0 3.0 1
ATOM 4 CA  LYS A 2 6.0 2.0 3.0 1
ATOM 5 CA  MET A 1 9.9 9.9 9.9 2
#
"""


class ParsePdb(unittest.TestCase):
    def setUp(self):
        self.s = structure.read(TINY)

    def test_chains_and_counts(self):
        self.assertEqual(self.s["format"], "pdb")
        self.assertEqual([c["id"] for c in self.s["chains"]], ["A", "B"])
        a = self.s["chains"][0]
        self.assertEqual((a["n_residues"], a["first"], a["last"], a["n_het"]), (4, 10, 301, 1))
        self.assertEqual(self.s["source"], "local")

    def test_residue_numbers_come_from_the_file(self):
        """A hotspot is written in the input's own numbering, so nothing here may renumber."""
        b = [r for r in self.s["residues"] if r["chain"] == "B"]
        self.assertEqual([(r["seq"], r["name"]) for r in b], [(200, "LEU"), (201, "TRP")])

    def test_the_label_sits_on_the_first_ca_not_a_later_model(self):
        a10 = [r for r in self.s["residues"] if r["chain"] == "A" and r["seq"] == 10][0]
        self.assertEqual(a10["xyz"], [12.560, 13.207, 10.000])

    def test_an_altloc_is_one_residue_at_its_a_conformer(self):
        a11 = [r for r in self.s["residues"] if r["chain"] == "A" and r["seq"] == 11]
        self.assertEqual(len(a11), 1)
        self.assertEqual(a11[0]["xyz"][0], 15.100)

    def test_water_is_marked_het_so_the_page_can_hide_it(self):
        het = [r for r in self.s["residues"] if r["het"]]
        self.assertEqual([(r["chain"], r["seq"], r["name"]) for r in het], [("A", 301, "HOH")])


class ParseCif(unittest.TestCase):
    def test_atom_site_loop(self):
        s = structure.parse(CIF)
        self.assertEqual(s["format"], "cif")
        self.assertEqual([(r["chain"], r["seq"], r["name"]) for r in s["residues"]],
                         [("A", 1, "MET"), ("A", 2, "LYS")])
        self.assertEqual(s["residues"][0]["xyz"], [2.0, 2.0, 3.0])       # the model-1 CA


class Fetching(unittest.TestCase):
    def test_a_non_structure_path_is_refused_before_any_read(self):
        t = FakeTransport({})
        for path in ("/hpc/x/job.sbatch", "/hpc/x/notes.txt", "/hpc/x/../etc/passwd"):
            with self.assertRaises(structure.StructureError) as cm:
                structure.read(path, None, t)
            self.assertEqual(cm.exception.code, "bad_suffix")
        self.assertEqual(t.calls, [])

    def test_a_cluster_path_is_read_through_the_read_only_transport(self):
        text = Path(TINY).read_text()
        t = FakeTransport({"cat": text})
        s = structure.read("/hpc/group/dhvi/x/tiny.pdb", None, ReadOnlyTransport(t))
        self.assertEqual(s["source"], "cluster")
        self.assertEqual(len(s["chains"]), 2)
        self.assertIn("bash -s", t.calls[0][0])

    def test_missing_on_both_sides(self):
        t = FakeTransport({"cat": "__PLAIN_NO_FILE__\n"})
        with self.assertRaises(structure.StructureError) as cm:
            structure.read("/hpc/nope.pdb", None, t)
        self.assertEqual(cm.exception.code, "not_found")

    def test_too_big_is_a_message_not_a_download(self):
        t = FakeTransport({"cat": "__PLAIN_TOO_BIG__ 90000000\n"})
        with self.assertRaises(structure.StructureError) as cm:
            structure.read("/hpc/huge.cif", None, t)
        self.assertEqual(cm.exception.code, "too_big")
        self.assertIn("90.0 MB", cm.exception.message)

    def test_a_relative_path_that_is_not_here_is_not_guessed_to_be_remote(self):
        with self.assertRaises(structure.StructureError) as cm:
            structure.read("nope.pdb", None, FakeTransport({}))
        self.assertEqual(cm.exception.code, "not_found")


class SchemaRoles(unittest.TestCase):
    """The viewer is driven by roles in the schema, not by parameter names."""

    def test_every_hotspot_field_declares_its_syntax(self):
        from plain import schema
        found = []
        for tool, params in schema.SCHEMA.items():
            for name, spec in params.items():
                if spec.get("role") == "hotspots":
                    found.append((tool, name))
                    self.assertIn(spec.get("syntax"), ("bracket", "plain"),
                                  "%s.%s must say how the tool spells a residue list" % (tool, name))
        self.assertEqual(sorted(found), [("rfd1", "hotspots"), ("rfd4", "hotspots"),
                                         ("rfd4_search", "hotspots")])

    def test_every_role_that_is_written_declares_a_known_syntax(self):
        """A value the viewer writes must be spelled the way that tool reads it, or the job runs
        with the field quietly ignored. rfd1 takes [A1-100/0 60-80], rfd4 takes A17-60,A70-131."""
        from plain import schema
        allowed = {"hotspots": ("bracket", "plain"), "contigs": ("rfd_binder",), "segments": ("comma",)}
        seen = {}
        for tool, params in schema.SCHEMA.items():
            for name, spec in params.items():
                role = spec.get("role")
                if role in allowed:
                    seen.setdefault(role, []).append((tool, name))
                    self.assertIn(spec.get("syntax"), allowed[role], "%s.%s" % (tool, name))
        self.assertEqual(sorted(seen["contigs"]), [("rfd1", "contigs")])
        self.assertEqual(sorted(seen["segments"]),
                         [("rfd4", "target_contig"), ("rfd4_search", "target_contig"),
                          ("rfdesign", "contigs")])

    def test_only_one_field_per_role_per_tool(self):
        """The page takes the first field of a role, so two would make the choice silent."""
        from plain import schema
        for tool, params in schema.SCHEMA.items():
            roles = [s["role"] for s in params.values() if s.get("role")]
            self.assertEqual(sorted(roles), sorted(set(roles)), "%s has a repeated role" % tool)

    def test_a_tool_with_hotspots_also_has_a_structure_to_click(self):
        from plain import schema
        for tool, params in schema.SCHEMA.items():
            if any(s.get("role") == "hotspots" for s in params.values()):
                self.assertTrue(any(s.get("role") == "structure" for s in params.values()),
                                "%s offers hotspots with no structure field to pick them from" % tool)

    def test_a_structure_field_is_a_file_field(self):
        from plain import schema
        for tool, params in schema.SCHEMA.items():
            for name, spec in params.items():
                if spec.get("role") == "structure":
                    self.assertEqual(spec["type"], "file", "%s.%s" % (tool, name))


if __name__ == "__main__":
    unittest.main()

"""Tests for plain/pdbfetch.py and the route that uses it.

Every test here injects an opener, and the two that go through the HTTP route patch
`urllib.request.urlopen` itself. Nothing in this file is allowed to reach the network: a test suite
that quietly depends on rcsb.org being up is a test suite that fails on a plane, and one that
downloads on every run is rude to a public database.

What is being proved, beyond "it parses": that an accession turns into a file in the SAME staging
directory a picked file lands in (so nothing downstream changes), that the chain list comes back
with it (picking the wrong chain is the silent failure this is meant to prevent), and that the
request carries an accession and nothing else about the person using it.
"""
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui"))

try:
    from fastapi.testclient import TestClient
    import server
except Exception:                                    # pragma: no cover
    TestClient = None

from plain import pdbfetch                                            # noqa: E402
from plain.transport import FakeTransport, ReadOnlyTransport          # noqa: E402

PROF = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
TOKEN = "t" * 20

#: Two chains and a water, which is what a real entry looks like and is the case the chain list is
#: for: chain W has residues and is not a target.
CIF = """data_5DJT
_struct.title     'Crystal structure of a LOV2 domain'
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
ATOM   1  CA ALA A 404 1.0 1.0 1.0
ATOM   2  CA GLY A 405 2.0 1.0 1.0
ATOM   3  CA LEU A 406 3.0 1.0 1.0
ATOM   4  CA SER B 10  4.0 1.0 1.0
HETATM 5  O  HOH W 501 9.0 9.0 9.0
#
"""
AF_JSON = json.dumps([{"cifUrl": "https://alphafold.ebi.ac.uk/files/AF-P01375-F1-model_v7.cif",
                       "uniprotDescription": "Tumor necrosis factor"}]).encode()


class FakeResponse(io.BytesIO):
    """Enough of an HTTP response for `_read`: a context manager that yields bytes once."""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener(pages, seen=None):
    def open_(req, timeout=None):
        if seen is not None:
            seen.append(req)
        url = req.full_url
        if url not in pages:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return FakeResponse(pages[url])
    return open_


PDB_PAGES = {pdbfetch.PDB_URL % "5DJT": CIF.encode()}
AF_PAGES = {pdbfetch.AFDB_API % "P01375": AF_JSON,
            "https://alphafold.ebi.ac.uk/files/AF-P01375-F1-model_v7.cif": CIF.encode()}


class IdentifyTests(unittest.TestCase):
    def test_a_pdb_id_and_an_accession_are_told_apart_without_asking(self):
        self.assertEqual(pdbfetch.identify("5djt"), ("pdb", "5DJT"))
        self.assertEqual(pdbfetch.identify(" 1TNF "), ("pdb", "1TNF"))
        self.assertEqual(pdbfetch.identify("P01375"), ("alphafold", "P01375"))
        self.assertEqual(pdbfetch.identify("af-q9nyl2-f1"), ("alphafold", "Q9NYL2"))

    def test_anything_else_is_refused_rather_than_guessed(self):
        for bad in ("", "   ", "5DJT.cif", "LOV2", "P0137", "http://example.com/x.pdb", "A1B2C3D4E"):
            with self.assertRaises(pdbfetch.FetchError, msg=bad):
                pdbfetch.identify(bad)

    def test_the_refusal_says_what_a_good_one_looks_like(self):
        try:
            pdbfetch.identify("LOV2")
        except pdbfetch.FetchError as exc:
            self.assertIn("5DJT", exc.hint)
            self.assertEqual(exc.code, "bad_id")


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.dest = Path(tempfile.mkdtemp())

    def test_a_pdb_id_becomes_a_staged_file_in_the_usual_place(self):
        j = pdbfetch.fetch("5djt", self.dest, opener=opener(PDB_PAGES))
        self.assertEqual(j["id"], "5DJT")
        self.assertEqual(j["source"], "pdb")
        p = Path(j["path"])
        self.assertTrue(p.is_file())
        self.assertEqual(p.parent.resolve(), self.dest.resolve(),
                         "a fetched target must land where a picked one lands, or the submit path "
                         "would need a second case")
        self.assertEqual(p.read_text(), CIF)
        self.assertEqual(j["bytes"], len(CIF))

    def test_the_chain_list_comes_back_and_marks_the_solvent_chain(self):
        j = pdbfetch.fetch("5DJT", self.dest, opener=opener(PDB_PAGES))
        by = {c["id"]: c for c in j["chains"]}
        self.assertEqual(sorted(by), ["A", "B", "W"])
        self.assertEqual(by["A"]["polymer"], 3)
        self.assertFalse(by["A"]["solvent_only"])
        self.assertTrue(by["W"]["solvent_only"], "a water chain must never be offered as a target")
        self.assertEqual(j["suggest_chain"], "A", "the longest polymer chain, not the first one")

    def test_the_title_is_read_so_the_wrong_entry_is_visible(self):
        j = pdbfetch.fetch("5DJT", self.dest, opener=opener(PDB_PAGES))
        self.assertEqual(j["title"], "Crystal structure of a LOV2 domain")

    def test_nothing_about_the_person_is_sent(self):
        seen = []
        pdbfetch.fetch("5DJT", self.dest, opener=opener(PDB_PAGES, seen))
        self.assertEqual(len(seen), 1)
        req = seen[0]
        self.assertEqual(req.full_url, "https://files.rcsb.org/download/5DJT.cif")
        # Header names arrive capitalised through Request; what matters is that there is exactly
        # one and it names the kit.
        self.assertEqual([v for v in req.headers.values()], [pdbfetch.USER_AGENT])

    def test_an_unknown_id_is_a_404_the_person_can_act_on(self):
        with self.assertRaises(pdbfetch.FetchError) as cm:
            pdbfetch.fetch("9ZZZ", self.dest, opener=opener(PDB_PAGES))
        self.assertEqual(cm.exception.code, "not_found")

    def test_a_body_without_coordinates_is_refused_instead_of_staged(self):
        pages = {pdbfetch.PDB_URL % "5DJT": b"<html>not here</html>"}
        with self.assertRaises(pdbfetch.FetchError) as cm:
            pdbfetch.fetch("5DJT", self.dest, opener=opener(pages))
        self.assertEqual(cm.exception.code, "not_a_structure")
        self.assertEqual(list(self.dest.iterdir()), [], "nothing is left behind")

    def test_the_size_cap_is_applied_while_reading(self):
        big = {pdbfetch.PDB_URL % "5DJT": b"x" * (pdbfetch.LIMIT + 10)}
        with self.assertRaises(pdbfetch.FetchError) as cm:
            pdbfetch.fetch("5DJT", self.dest, opener=opener(big))
        self.assertEqual(cm.exception.code, "too_big")

    def test_being_offline_says_so_and_does_not_look_like_a_bad_id(self):
        def dead(req, timeout=None):
            raise urllib.error.URLError("getaddrinfo failed")
        with self.assertRaises(pdbfetch.FetchError) as cm:
            pdbfetch.fetch("5DJT", self.dest, opener=dead)
        self.assertEqual(cm.exception.code, "offline")
        self.assertIn("files.rcsb.org", cm.exception.message)

    def test_the_alphafold_file_name_is_asked_for_never_built(self):
        """The model version moves (v4 today, v7 in this fixture). A template would 404 one day."""
        seen = []
        j = pdbfetch.fetch("P01375", self.dest, opener=opener(AF_PAGES, seen))
        self.assertEqual([r.full_url for r in seen],
                         ["https://alphafold.ebi.ac.uk/api/prediction/P01375",
                          "https://alphafold.ebi.ac.uk/files/AF-P01375-F1-model_v7.cif"])
        self.assertEqual(j["source"], "alphafold")
        self.assertEqual(j["title"], "Tumor necrosis factor")
        self.assertTrue(Path(j["path"]).name.endswith("AF-P01375-F1-model_v7.cif"))


@unittest.skipIf(TestClient is None, "fastapi not installed")
class RouteTests(unittest.TestCase):
    def app(self, staging=True):
        tmp = Path(tempfile.mkdtemp())
        self.up = tmp / "uploads"
        app = server.create_app(PROF, ReadOnlyTransport(FakeTransport({})), TOKEN,
                                audit_log=str(tmp / "audit.log"),
                                uploads_dir=self.up if staging else None)
        return TestClient(app, base_url="http://127.0.0.1:8765")

    def post(self, c, body):
        return c.post("/api/target/fetch", json=body, headers={"X-Plain-Token": TOKEN})

    def test_the_route_stages_the_entry_and_answers_with_its_local_path(self):
        c = self.app()
        with mock.patch("urllib.request.urlopen", opener(PDB_PAGES)):
            r = self.post(c, {"id": "5djt"})
        self.assertEqual(r.status_code, 200, r.text)
        j = r.json()
        self.assertEqual(Path(j["path"]).parent.resolve(), self.up.resolve())
        self.assertEqual(j["suggest_chain"], "A")

    def test_a_bad_accession_is_400_and_an_unknown_one_is_404(self):
        c = self.app()
        with mock.patch("urllib.request.urlopen", opener(PDB_PAGES)):
            self.assertEqual(self.post(c, {"id": "LOV2"}).status_code, 400)
            self.assertEqual(self.post(c, {"id": "9ZZZ"}).status_code, 404)
            self.assertEqual(self.post(c, {}).status_code, 400)

    def test_a_console_with_no_staging_directory_refuses(self):
        """--read-only gets no staging directory, so this writes nothing there either."""
        c = self.app(staging=False)
        r = self.post(c, {"id": "5DJT"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["code"], "no_staging")


if __name__ == "__main__":
    unittest.main()

"""Tests for the file picker: plain/uploads.py and the two /api/files routes.

Nothing here touches a cluster. Staging a picked file is a purely local copy, and the point of the
feature is that the submit path afterwards is unchanged: the field ends up holding a local path, the
same kind somebody would have typed, and `core.prepare_files` still does the scp at submit time.

What is pinned here is mostly what must NOT happen: a name from a browser must not be able to steer
where the file lands, a huge body must not be accepted, a half-written file must not survive to look
like a valid input, and the suite must not write into the kit's own uploads/.

    python -m unittest discover -s tests/unit -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import uploads                                               # noqa: E402

PROF = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())


class NameTests(unittest.TestCase):
    def test_a_name_cannot_point_anywhere(self):
        """The browser sends this string. Every one of these used to be a way out of the directory."""
        for raw in ("../../.ssh/config", r"..\..\.ssh\config", "/etc/passwd", r"C:\Windows\win.ini",
                    "....//evil.pdb", "a/b/c/target.pdb"):
            got = uploads.safe_name(raw)
            self.assertNotIn("/", got, raw)
            self.assertNotIn("\\", got, raw)
            self.assertFalse(got.startswith("."), raw)

    def test_the_extension_survives_because_it_is_what_tells_a_tool_what_it_got(self):
        self.assertTrue(uploads.safe_name("my target.pdb").endswith(".pdb"))
        self.assertEqual(uploads.safe_name("my target.pdb"), "my_target.pdb")
        self.assertTrue(uploads.safe_name("x" * 300 + ".cif").endswith(".cif"))
        self.assertLessEqual(len(uploads.safe_name("x" * 300 + ".cif")), 90)

    def test_a_windows_device_name_is_not_a_filename(self):
        """`con`, `nul`, `com1`: opening one of these on Windows talks to a device, not a file."""
        for raw in ("con", "NUL", "com1.pdb", "LPT9"):
            self.assertNotIn(uploads.safe_name(raw).split(".")[0].lower(), {"con", "nul", "com1", "lpt9"})

    def test_an_unusable_name_becomes_the_fallback_rather_than_empty(self):
        self.assertEqual(uploads.safe_name("..."), "picked")
        self.assertEqual(uploads.safe_name(""), "picked")
        self.assertEqual(uploads.safe_name(None), "picked")


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.dest = Path(tempfile.mkdtemp()) / "stage"

    def test_it_lands_inside_the_directory_it_was_given(self):
        r = uploads.save([b"ATOM\n"], "../../escape.pdb", self.dest)
        self.assertEqual(Path(r["path"]).parent.resolve(), self.dest.resolve())
        self.assertTrue(r["name"].endswith("escape.pdb"))
        self.assertEqual(r["bytes"], 5)

    def test_two_picks_of_the_same_file_do_not_overwrite_each_other(self):
        """A run already planned against the first copy must not change meaning underneath it."""
        a = uploads.save([b"one"], "t.pdb", self.dest)
        b = uploads.save([b"two different"], "t.pdb", self.dest)
        self.assertNotEqual(a["path"], b["path"])
        self.assertEqual(Path(a["path"]).read_bytes(), b"one")

    def test_the_limit_is_enforced_while_reading_and_leaves_nothing_behind(self):
        chunks = [b"x" * 10] * 10
        with self.assertRaises(uploads.TooBig):
            uploads.save(chunks, "big.pdb", self.dest, limit=50)
        self.assertEqual(list(self.dest.glob("*")), [],
                         "a partial file looks like a valid input and must not survive")

    def test_an_empty_file_is_refused(self):
        with self.assertRaises(ValueError):
            uploads.save([b""], "empty.pdb", self.dest)
        self.assertEqual(list(self.dest.glob("*")), [])

    def test_the_listing_is_newest_first(self):
        uploads.save([b"a"], "first.pdb", self.dest)
        uploads.save([b"b"], "second.pdb", self.dest)
        names = [f["name"] for f in uploads.listing(self.dest)]
        self.assertEqual(len(names), 2)
        self.assertIn("second.pdb", names[0])

    def test_a_missing_directory_lists_as_empty_rather_than_raising(self):
        self.assertEqual(uploads.listing(self.dest / "nope"), [])


class RouteTests(unittest.TestCase):
    """The two routes, through the real app, with their own directories."""

    def setUp(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:                                     # pragma: no cover
            self.skipTest("the console's venv is not in use; see tests/run_tests.py")
        sys.path.insert(0, str(ROOT))
        from ui import server
        self.tmp = Path(tempfile.mkdtemp())
        self.server = server
        self.TestClient = TestClient
        self.H = {"x-plain-token": "tok", "host": "127.0.0.1"}

    def _client(self, staging=True):
        app = self.server.create_app(
            PROF, _NoCluster(), "tok",
            uploads_dir=(self.tmp / "stage") if staging else None,
            audit_log=self.tmp / "audit.log", outputs_dir=self.tmp / "out")
        return self.TestClient(app)

    def test_a_picked_file_comes_back_as_a_local_path_in_the_staging_directory(self):
        c = self._client()
        r = c.post("/api/files", content=b"ATOM\nEND\n",
                   headers=dict(self.H, **{"x-plain-filename": "../../t.pdb"}))
        self.assertEqual(r.status_code, 200)
        p = Path(r.json()["path"])
        self.assertEqual(p.parent.resolve(), (self.tmp / "stage").resolve())
        self.assertTrue(p.is_file())

    def test_a_read_only_console_has_no_staging_directory_and_says_so(self):
        """--read-only means this console changes nothing, and staging writes inside the kit."""
        r = self._client(staging=False).post("/api/files", content=b"x",
                                             headers=dict(self.H, **{"x-plain-filename": "a.pdb"}))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["code"], "no_staging")
        self.assertFalse(self._client(staging=False).get("/api/files", headers=self.H).json()["enabled"])

    def test_an_empty_pick_is_refused(self):
        r = self._client().post("/api/files", content=b"",
                                headers=dict(self.H, **{"x-plain-filename": "a.pdb"}))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["code"], "empty_file")

    def test_a_body_over_the_limit_is_refused_with_413(self):
        import plain.uploads as up
        real = up.LIMIT
        up.LIMIT = 16
        try:
            r = self._client().post("/api/files", content=b"x" * 64,
                                    headers=dict(self.H, **{"x-plain-filename": "big.pdb"}))
        finally:
            up.LIMIT = real
        self.assertEqual(r.status_code, 413)
        self.assertEqual(r.json()["code"], "too_big")

    def test_the_route_still_needs_the_session_token(self):
        r = self._client().post("/api/files", content=b"x", headers={"host": "127.0.0.1"})
        self.assertEqual(r.status_code, 401)


class KitIsNotWrittenToTests(unittest.TestCase):
    def test_the_suite_leaves_the_kits_own_uploads_alone(self):
        """Same rule as audit.log and outputs/: anything that writes inside the kit is handed its
        own directory by a test, and the real one is proved untouched."""
        here = ROOT / "uploads"
        before = sorted(p.name for p in here.iterdir()) if here.is_dir() else None
        RouteTests("test_a_picked_file_comes_back_as_a_local_path_in_the_staging_directory").run()
        after = sorted(p.name for p in here.iterdir()) if here.is_dir() else None
        self.assertEqual(before, after)


class _NoCluster:
    def run(self, *a, **k):
        raise AssertionError("this test must not reach a cluster")


if __name__ == "__main__":
    unittest.main()

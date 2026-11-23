"""plain_api.py and setup_profile.py: no cluster is ever reached (FakeTransport, temp files)."""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import plain_api                                                         # noqa: E402
from plain.transport import FakeTransport, ReadOnlyTransport             # noqa: E402


def _profile(tmp):
    out = Path(tmp) / "p.json"
    r = subprocess.run([sys.executable, str(ROOT / "setup_profile.py"), "--netid", "ab123",
                        "--workdir", "/hpc/home/ab123/plain", "--out", str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return out


class SetupProfile(unittest.TestCase):
    def test_placeholders_are_all_replaced_and_user_paths_are_per_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            prof = json.loads(_profile(tmp).read_text())
        self.assertEqual(prof["ssh"]["user"], "ab123")
        self.assertEqual(prof["runs"]["base_dir"], "/hpc/home/ab123/plain/plain_runs")
        self.assertEqual(prof["runs"]["scratch_dir"], "/cwork/ab123/scratch/plain")
        self.assertEqual(prof["tools"]["af3"]["msa_cache_dir"], "/hpc/home/ab123/plain/msa_cache")
        self.assertNotIn("__", json.dumps(prof))

    def test_refuses_bad_netid_and_unsafe_path(self):
        for args in (["--netid", "AB 1", "--workdir", "/x/y"], ["--netid", "ab123", "--workdir", "/x y"],
                     ["--netid", "ab123", "--workdir", "relative/path"]):
            r = subprocess.run([sys.executable, str(ROOT / "setup_profile.py"), "--out", "/nonexistent/p.json"] + args,
                               capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0, args)

    def test_site_profile_has_no_secrets_or_mail(self):
        d = json.loads((ROOT / "site_profile.json").read_text())
        d.pop("_readme")                                  # its own warning text names passwords
        text = json.dumps(d)
        for bad in ("@", "BEGIN", "password", "api_key"):
            self.assertNotIn(bad, text)


class Cli(unittest.TestCase):
    def _run(self, argv, responses):
        with tempfile.TemporaryDirectory() as tmp:
            prof = _profile(tmp)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = plain_api.main(["--profile", str(prof)] + argv, transport=ReadOnlyTransport(FakeTransport(responses)))
            return rc, json.loads(buf.getvalue())

    def test_outputs_lists_files_with_sizes(self):
        rc, out = self._run(["outputs", "20261110_120000_af3"], {"find": "120 a/model.cif\n30 summary.csv\n"})
        self.assertEqual(rc, 0)
        self.assertEqual(out["total_bytes"], 150)
        self.assertEqual(out["files"][1], {"path": "summary.csv", "bytes": 30})

    def test_outputs_missing_dir(self):
        rc, out = self._run(["outputs", "20261110_120000_af3"], {"find": "NO_OUT\n"})
        self.assertEqual((rc, out["found"]), (0, False))

    def test_bad_run_id_never_reaches_a_command(self):
        rc, out = self._run(["outputs", "x; rm -rf ~"], {})
        self.assertEqual((rc, out["code"]), (2, "bad_run_id"))

    def test_fetch_refuses_when_too_big_before_any_scp(self):
        rc, out = self._run(["fetch", "20261110_120000_af3", "--max-mb", "1"], {"find": "5000000 big.bin\n"})
        self.assertEqual((rc, out["code"]), (2, "too_big"))


if __name__ == "__main__":
    unittest.main()

"""Tests for ui/server.py with FakeTransport and an in-process client. No cluster, no real ssh.

Skipped when FastAPI is not installed (pip install -r ui/requirements.txt, ideally in ui/.venv).
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui"))

try:
    from fastapi.testclient import TestClient
    import server
except Exception:                                    # pragma: no cover
    TestClient = None

from plain.transport import FakeTransport, ReadOnlyTransport           # noqa: E402
from test_api import PROF, SACCT                                       # noqa: E402

TOKEN = "t" * 20


@unittest.skipIf(TestClient is None, "fastapi not installed")
class ServerTests(unittest.TestCase):
    def setUp(self):
        self.t = FakeTransport({"sacct": SACCT, "squeue": "a|RUNNING\nb|PENDING\n", "chk()": "OK|/lab/ProteinMPNN\n"})
        app = server.create_app(PROF, ReadOnlyTransport(self.t), TOKEN)
        self.c = TestClient(app, base_url="http://127.0.0.1:8765")
        self.h = {"X-Plain-Token": TOKEN}

    def test_index_embeds_token_and_never_caches(self):
        r = self.c.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn(TOKEN, r.text)
        self.assertNotIn("__TOKEN__", r.text)
        self.assertEqual(r.headers["cache-control"], "no-store")

    def test_api_requires_token(self):
        self.assertEqual(self.c.get("/api/runs").status_code, 401)
        self.assertEqual(self.c.get("/api/runs", headers={"X-Plain-Token": "wrong"}).status_code, 401)
        self.assertEqual(self.c.get("/api/runs", headers=self.h).status_code, 200)

    def test_foreign_host_and_origin_refused(self):
        evil = TestClient(server.create_app(PROF, ReadOnlyTransport(self.t), TOKEN), base_url="http://evil.example")
        self.assertEqual(evil.get("/").status_code, 403)
        r = self.c.get("/api/runs", headers=dict(self.h, Origin="https://evil.example"))
        self.assertEqual(r.status_code, 403)

    def test_runs_and_cache(self):
        j = self.c.get("/api/runs", headers=self.h).json()
        self.assertEqual(len(j["runs"]), 6)       # 4 toolbox runs + 1 maintenance + 1 external job
        part = self.c.get("/api/runs?limit=2", headers=self.h).json()
        self.assertEqual((len(part["runs"]), part["total"]), (2, 6))
        self.c.get("/api/runs", headers=self.h)
        self.assertEqual(sum("sacct" in c for c, _ in self.t.calls), 1)       # second call served from cache
        self.c.post("/api/refresh", headers=self.h)
        self.c.get("/api/runs", headers=self.h)
        self.assertEqual(sum("sacct" in c for c, _ in self.t.calls), 2)

    def test_queue_and_me(self):
        q = self.c.get("/api/queue", headers=self.h).json()
        self.assertEqual((q["running"], q["pending"]), (1, 1))
        m = self.c.get("/api/me", headers=self.h).json()
        self.assertTrue(m["read_only"])

    def test_bad_run_id_is_400_and_never_reaches_transport(self):
        n = len(self.t.calls)
        r = self.c.get("/api/runs/..%2Fetc/log", headers=self.h)
        self.assertIn(r.status_code, (400, 404))
        r = self.c.get("/api/runs/20261110_090000_x;rm/log", headers=self.h)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["code"], "bad_run_id")
        self.assertEqual(len(self.t.calls), n)

    def test_transport_failure_is_reported_not_raised(self):
        bad = FakeTransport({}, returncode=255)
        c = TestClient(server.create_app(PROF, ReadOnlyTransport(bad), TOKEN), base_url="http://127.0.0.1:8765")
        r = c.get("/api/runs", headers=self.h)
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["code"], "sacct_failed")

    def test_vendor_serves_the_library_and_nothing_else(self):
        ok = self.c.get("/vendor/3Dmol-min.js")
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.headers["content-type"].startswith("application/javascript"))
        for bad in ("/vendor/README.md", "/vendor/..%2Findex.html", "/vendor/../server.py"):
            self.assertEqual(self.c.get(bad).status_code, 404, bad)

    def test_there_is_no_write_route(self):
        for path in ("/api/runs", "/api/submit", "/api/cancel"):
            self.assertIn(self.c.post(path, headers=self.h).status_code, (404, 405))


@unittest.skipIf(TestClient is None, "fastapi not installed")
class SchemaAndPreviewTests(unittest.TestCase):
    """The schema route and /api/preview, which renders a job without creating or sending one."""

    def setUp(self):
        import json
        prof = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
        self.t = FakeTransport({})
        app = server.create_app(prof, ReadOnlyTransport(self.t), TOKEN)
        self.c = TestClient(app, base_url="http://127.0.0.1:8765")
        self.h = {"X-Plain-Token": TOKEN}
        self.base = prof["runs"]["base_dir"]

    def post(self, body):
        return self.c.post("/api/preview", headers=self.h, json=body)

    def test_schema_needs_a_token_and_describes_every_tool(self):
        self.assertEqual(self.c.get("/api/schema").status_code, 401)
        j = self.c.get("/api/schema", headers=self.h).json()
        self.assertIn("optimize_mpnn", j["drivers"])
        self.assertNotIn("optimize_mpnn", j["tools"])
        mpnn = j["tools"]["mpnn"]["params"]
        self.assertEqual(mpnn["num_seqs"]["type"], "int")
        self.assertEqual(mpnn["num_seqs"]["default"], 8)
        self.assertTrue(mpnn["pdb"]["upload"])
        self.assertIn("label", j["run_fields"])

    def test_preview_renders_the_script_without_touching_the_cluster(self):
        j = self.post({"tool": "mpnn", "label": "demo",
                       "params": {"pdb": "/g/x.pdb", "chains": "A", "num_seqs": "4"}}).json()
        self.assertTrue(j["ok"])
        self.assertFalse(j["submitted"])
        self.assertTrue(j["script"].startswith("#!/bin/bash"))
        self.assertIn("protein_mpnn_run.py", j["script"])
        self.assertIn("--num_seq_per_target 4", j["script"])
        self.assertTrue(j["run_dir"].startswith(self.base + "/"))
        self.assertTrue(j["run_id"].endswith("_mpnn_demo"))
        self.assertEqual(self.t.calls, [], "preview must make no cluster call at all")

    def test_preview_reports_problems_instead_of_rendering(self):
        j = self.post({"tool": "mpnn", "params": {"pdb": "/g/x.pdb", "num_seq": "4"}}).json()
        self.assertFalse(j["ok"])
        self.assertNotIn("script", j)
        self.assertEqual(sorted(p["code"] for p in j["problems"]), ["missing", "unknown"])

    def test_an_adapter_refusal_becomes_a_message_not_a_crash(self):
        """SystemExit is a BaseException: unguarded it would escape every handler."""
        r = self.post({"tool": "rfd4", "params": {"target": "/g/t.pdb", "mode": "hallucinate"}})
        self.assertEqual(r.status_code, 200)
        self.assertIn("not_a_choice", [p["code"] for p in r.json()["problems"]])
        r2 = self.post({"tool": "rfaa", "params": {"fasta": "/g/a.fa", "config": "/g/c.yaml"}})
        self.assertEqual(r2.status_code, 200)
        self.assertFalse(r2.json()["ok"])

    def test_cpu_switch_drops_the_gpu_request(self):
        """Overriding only the partition would ask a CPU node for a GPU, which sbatch refuses."""
        p = {"pdb": "/g/t.pdb", "contigs": "[A1-100/0 60-80]"}
        gpu = self.post({"tool": "rfd1", "params": p}).json()["script"]
        cpu = self.post({"tool": "rfd1", "cpu": "true", "params": p}).json()["script"]
        self.assertIn("--gres", gpu)
        self.assertNotIn("--gres", cpu)

    def test_a_cpu_only_tool_never_asks_for_a_gpu(self):
        self.assertNotIn("--gres", self.post({"tool": "seqkit",
                                              "params": {"args": "stats $IN"}}).json()["script"])

    def test_structure_route_reads_a_local_file_without_uploading_it(self):
        r = self.c.get("/api/structure", headers=self.h,
                       params={"path": str(ROOT / "tests" / "tiny.pdb")})
        self.assertEqual(r.status_code, 200)
        j = r.json()
        self.assertEqual([c["id"] for c in j["chains"]], ["A", "B"])
        self.assertEqual(j["source"], "local")
        self.assertIn("ATOM", j["text"])
        self.assertEqual(self.t.calls, [], "a local structure must not touch the cluster")

    def test_structure_route_refuses_a_non_structure_and_reports_a_missing_one(self):
        bad = self.c.get("/api/structure", headers=self.h, params={"path": "/hpc/x/job.sbatch"})
        self.assertEqual((bad.status_code, bad.json()["code"]), (400, "bad_suffix"))
        self.t.responses["gone.pdb"] = "__PLAIN_NO_FILE__\n"     # as the cluster script reports it
        gone = self.c.get("/api/structure", headers=self.h, params={"path": "/hpc/x/gone.pdb"})
        self.assertEqual(gone.status_code, 404)

    def test_an_incomplete_profile_names_the_missing_key(self):
        """A hand-edited or half-written profile must not become a 502 with the reason in the terminal.

        The person running the GUI reads the page, not the console, and the adapters reach into the
        profile with plain subscripts (`prof["runtime"]["main_venv"]`), so a missing block is a KeyError.
        """
        import json
        prof = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
        prof.pop("runtime")
        c = TestClient(server.create_app(prof, ReadOnlyTransport(FakeTransport({},)), TOKEN),
                       base_url="http://127.0.0.1:8765")
        r = c.post("/api/preview", headers=self.h,
                   json={"tool": "mpnn", "params": {"pdb": "/g/x.pdb", "chains": "A"}})
        self.assertEqual(r.status_code, 200)
        j = r.json()
        self.assertFalse(j["ok"])
        self.assertEqual([p["code"] for p in j["problems"]], ["profile_incomplete"])
        self.assertIn("runtime", j["problems"][0]["message"])

    def test_a_local_file_is_listed_as_an_upload_and_rewritten(self):
        local = str(ROOT / "tests" / "smoke.fasta")
        j = self.post({"tool": "seqkit", "params": {"args": "stats $IN", "infile": local}}).json()
        self.assertTrue(j["ok"])
        self.assertEqual([u["param"] for u in j["uploads"]], ["infile"])
        self.assertTrue(j["uploads"][0]["remote"].endswith("/inputs/smoke.fasta"))
        self.assertIn("/inputs/smoke.fasta", j["script"])
        self.assertEqual(self.t.calls, [], "listing an upload must not perform it")


if __name__ == "__main__":
    unittest.main()

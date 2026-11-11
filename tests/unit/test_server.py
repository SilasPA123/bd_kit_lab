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

    def test_there_is_no_write_route(self):
        for path in ("/api/runs", "/api/submit", "/api/cancel"):
            self.assertIn(self.c.post(path, headers=self.h).status_code, (404, 405))


if __name__ == "__main__":
    unittest.main()

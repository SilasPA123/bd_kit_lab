"""Tests for ui/server.py with FakeTransport and an in-process client. No cluster, no real ssh.

Skipped when FastAPI is not installed (pip install -r ui/requirements.txt, ideally in ui/.venv).
"""
import re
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

    def test_the_page_is_not_served_to_whoever_merely_reaches_the_port(self):
        """Found by review of the onsite commit, and it was a real hole.

        This used to serve the page, token embedded, to any unauthenticated GET. On a laptop that
        was an accepted exposure because 127.0.0.1 is one person. On a shared login node it is not:
        every other logged-in user can reach the port, and the token authorises POST /api/runs, so
        they could submit under this NetID into this person's run directory.
        """
        fresh = TestClient(server.create_app(PROF, ReadOnlyTransport(self.t), TOKEN),
                           base_url="http://127.0.0.1:8765")
        r = fresh.get("/")
        self.assertEqual(r.status_code, 401)
        self.assertNotIn(TOKEN, r.text)                     # above all: the token does not leak
        self.assertEqual(r.json()["code"], "no_session")
        self.assertEqual(r.headers["cache-control"], "no-store")

    def test_a_wrong_token_in_the_link_is_not_a_session(self):
        fresh = TestClient(server.create_app(PROF, ReadOnlyTransport(self.t), TOKEN),
                           base_url="http://127.0.0.1:8765")
        r = fresh.get("/?t=not-the-token")
        self.assertEqual(r.status_code, 401)
        self.assertNotIn(TOKEN, r.text)

    def _app(self):
        app = server.create_app(PROF, ReadOnlyTransport(self.t), TOKEN)
        return app, TestClient(app, base_url="http://127.0.0.1:8765")

    def test_the_printed_link_works_and_then_the_url_is_clean(self):
        """The session id arrives in the URL, is exchanged for an HttpOnly cookie, and the redirect
        takes it out of the address bar, the history and any Referer. Jupyter's flow."""
        app, fresh = self._app()
        sid = app.state.session_id
        r = fresh.get("/?t=" + sid)                  # TestClient follows the 303 and keeps the cookie
        self.assertEqual(r.status_code, 200)
        self.assertIn(TOKEN, r.text)                 # the page still needs the API token in its markup
        self.assertNotIn("__TOKEN__", r.text)
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertNotIn("t=", str(r.url))           # the landed URL carries no secret
        self.assertEqual(fresh.cookies.get(server.COOKIE), sid)
        # and a plain reload now works, which is the whole point of the cookie
        self.assertEqual(fresh.get("/").status_code, 200)

    def test_the_cookie_never_holds_the_api_token(self):
        """Found by review, and it was the sharper of the two findings.

        Cookies are scoped by HOST and not by port, and a URL's port is not part of its "site"
        either, so SameSite=Strict does not stop a top-level navigation to another loopback port.
        On a shared node another user can listen on 127.0.0.1:9000, and one visit there sends them
        every cookie this host has set. With the API token as the cookie value, that WAS API access.
        """
        app, fresh = self._app()
        sid = app.state.session_id
        self.assertNotEqual(sid, TOKEN)                      # two secrets, not one used twice
        r = fresh.get("/?t=" + sid, follow_redirects=False)
        setc = r.headers["set-cookie"]
        self.assertIn(sid, setc)
        self.assertNotIn(TOKEN, setc)                        # the one that matters
        # and the session id is NOT accepted as the API credential, so the two cannot be confused
        self.assertEqual(fresh.get("/api/runs", headers={"X-Plain-Token": sid}).status_code, 401)

    def test_the_api_token_is_not_accepted_as_a_session(self):
        """The mirror of the test above: the two secrets do not substitute for each other in either
        direction, so neither one being leaked is quietly equivalent to the other."""
        app, fresh = self._app()
        self.assertEqual(fresh.get("/?t=" + TOKEN).status_code, 401)

    def test_the_cookie_is_httponly_and_samesite_strict(self):
        app, fresh = self._app()
        r = fresh.get("/?t=" + app.state.session_id, follow_redirects=False)
        setc = r.headers["set-cookie"].lower()
        self.assertIn("httponly", setc)                      # no script can read it
        self.assertIn("samesite=strict", setc)               # no cross-site request carries it

    def test_the_cookie_name_carries_the_port(self):
        """Cookies are not isolated by port, so two consoles on one machine would overwrite each
        other's session. This is the plain-bug half of the same fact."""
        self.assertEqual(server.cookie_name(8765), "plain_session_8765")
        self.assertNotEqual(server.cookie_name(8765), server.cookie_name(8766))
        import inspect
        self.assertIn("cookie=cookie_name(a.port)", inspect.getsource(server.main))

    def test_the_api_token_never_reaches_a_url_or_argv(self):
        """A secret in a URL is a secret in the history, the Referer and a child process's argv,
        and on a shared node /proc makes argv readable by everyone. `main` puts only the session id
        there, and launches no browser at all in onsite mode."""
        import inspect
        src = inspect.getsource(server.main)
        self.assertIn('session_url = url + "?t=" + app.state.session_id', src)
        self.assertNotIn('"?t=" + token', src)
        self.assertNotIn('webbrowser.open(url)', src)        # the plain url lands on the 401
        self.assertIn("a.no_browser or a.onsite or a.uds", src)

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

    def test_a_server_without_a_writer_cannot_submit(self):
        """This app is built with writer=None, so the submit route exists and refuses. That is a
        stronger claim than the route being absent: the refusal is what a --read-only console does."""
        r = self.c.post("/api/runs", headers=self.h, json={"plan_token": "x", "confirm": "true"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["code"], "read_only")
        self.assertTrue(self.c.get("/api/me", headers=self.h).json()["read_only"])

    def test_no_other_write_route_exists(self):
        for path in ("/api/submit", "/api/cancel", "/api/fetch", "/api/runs/cancel"):
            self.assertIn(self.c.post(path, headers=self.h, json={}).status_code, (404, 405), path)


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

    def test_schema_carries_this_profiles_real_slurm_values(self):
        """The Slurm fold shows these as placeholders in fields flagged `profile`, so they must be
        what the job would really get. The schema's own `time` example says 04:00:00; the profile
        says 12:00:00, and the job gets 12:00:00."""
        import json
        prof = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
        d = self.c.get("/api/schema", headers=self.h).json()["slurm_defaults"]
        self.assertEqual(d["gpu"]["time"], prof["slurm"]["time"])
        self.assertEqual(d["gpu"]["gres"], prof["slurm"]["gres"])
        self.assertEqual(d["cpu"]["partition"], prof["cpu_slurm"]["partition"])
        self.assertNotIn("gres", d["cpu"], "the CPU block must not advertise a GPU")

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


@unittest.skipIf(TestClient is None, "fastapi not installed")
class PlanRouteTests(unittest.TestCase):
    """POST /api/runs/plan: the preflight. Still no route that writes on the cluster."""

    def setUp(self):
        import json
        from test_plan import NODES, SPACE                  # the real sinfo/df shapes
        from plain import api as papi
        prof = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
        # Every path in the profile reports OK. A health reply that names only ONE path leaves the
        # rest UNCHECKED, which api.health correctly reads as `missing`, so the plan would fail its
        # access check for a reason that has nothing to do with what is being tested.
        ok = "".join("OK|%s\n" % p for _t, _k, _kind, p in papi.profile_paths(prof))
        self.t = FakeTransport({"p_info": SPACE + NODES + "P|/hpc/x/t.pdb|file|4096\n",
                                "sacct": SACCT, "chk()": ok})
        app = server.create_app(prof, ReadOnlyTransport(self.t), TOKEN)
        self.c = TestClient(app, base_url="http://127.0.0.1:8765")
        self.h = {"X-Plain-Token": TOKEN}

    def post(self, body):
        return self.c.post("/api/runs/plan", headers=self.h, json=body)

    def body(self, **kw):
        return dict({"tool": "mpnn", "params": {"pdb": "/hpc/x/t.pdb", "chains": "A"}}, **kw)

    def test_a_plan_returns_the_script_the_checks_and_a_token(self):
        j = self.post(self.body(label="demo")).json()
        self.assertTrue(j["ok"])
        self.assertFalse(j["submitted"])
        self.assertTrue(j["run_id"].endswith("_mpnn_demo"))
        self.assertEqual(len(j["plan_token"]), 64)
        self.assertIn("protein_mpnn_run.py", j["script"])
        ids = [c["id"] for c in j["checks"]]
        for cid in ("tool_access", "input_pdb", "run_dir", "space"):
            self.assertIn(cid, ids)

    def test_a_plan_writes_nothing_on_the_cluster(self):
        self.post(self.body())
        for cmd, stdin in self.t.calls:
            self.assertTrue(cmd.startswith(("bash -s", "sacct", "squeue", "sinfo")), cmd)
            for verb in ("sbatch", "scancel", "mkdir", "scp ", "rsync"):
                self.assertNotIn(verb, (stdin or ""), verb)

    def test_the_schema_is_validated_before_the_cluster_is_touched(self):
        n = len(self.t.calls)
        j = self.post({"tool": "mpnn", "params": {"num_seq": "4"}}).json()
        self.assertFalse(j["ok"])
        # pdb and chains are both required, and `num_seq` is a near-miss for `num_seqs`
        self.assertEqual(sorted(p["code"] for p in j["problems"]), ["missing", "missing", "unknown"])
        self.assertEqual(sorted(p["param"] for p in j["problems"] if p["code"] == "missing"),
                         ["chains", "pdb"])
        self.assertEqual(len(self.t.calls), n, "a bad form must not reach the cluster")

    def test_an_adapter_refusal_is_a_message_not_a_crash(self):
        r = self.post({"tool": "rfd4", "params": {"target": "/g/t.pdb", "mode": "hallucinate"}})
        self.assertEqual(r.status_code, 200)
        self.assertIn("not_a_choice", [p["code"] for p in r.json()["problems"]])

    def test_an_unreachable_cluster_is_a_502_with_a_code(self):
        bad = FakeTransport({}, returncode=255)
        import json
        prof = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
        c = TestClient(server.create_app(prof, ReadOnlyTransport(bad), TOKEN),
                       base_url="http://127.0.0.1:8765")
        r = c.post("/api/runs/plan", headers=self.h, json=self.body())
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["code"], "cluster_unreachable")

    def test_a_plan_still_answers_when_sacct_and_health_are_unavailable(self):
        """Degrading to `unknown` is the point: a plan that refused to render because accounting was
        down would be worse than one that says it could not check the history."""
        self.t.responses = {"p_info": self.t.responses["p_info"]}      # sacct and health answer ""
        self.t.returncode = 0
        j = self.post(self.body()).json()
        self.assertTrue(j["ok"])
        self.assertEqual(j["estimate"]["history"]["n"], 0)

    def test_the_token_changes_when_a_parameter_changes(self):
        a = self.post(self.body(label="x")).json()["plan_token"]
        b = self.post(self.body(label="x", params={"pdb": "/hpc/x/t.pdb", "chains": "A",
                                                   "num_seqs": "64"})).json()["plan_token"]
        self.assertNotEqual(a, b)

    def test_a_plan_alone_submits_nothing(self):
        j = self.post(self.body()).json()
        self.assertFalse(j["submitted"])
        self.assertFalse(j["can_submit"], "this app has no writer")
        for cmd, _stdin in self.t.calls:
            self.assertFalse(cmd.startswith("sbatch"), cmd)


@unittest.skipIf(TestClient is None, "fastapi not installed")
class SubmitRouteTests(unittest.TestCase):
    """POST /api/runs: plan first, then send that plan. The writer is fake, so no test reaches ssh."""

    def setUp(self):
        import json
        from plain import api as papi, submit as psub
        from test_plan import NODES, SPACE
        prof = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
        ok = "".join("OK|%s\n" % p for _t, _k, _kind, p in papi.profile_paths(prof))
        self.t = FakeTransport({"p_info": SPACE + NODES + "P|/hpc/x/t.pdb|file|4096\n",
                                "sacct": SACCT, "chk()": ok})
        self.w = psub.FakeWriter()
        # Its own audit log. The default is the kit's audit.log, a record of REAL submissions, and the
        # first version of these tests filled it with entries for jobs that never existed.
        import tempfile
        self.log = Path(tempfile.mkdtemp()) / "audit.log"
        app = server.create_app(prof, ReadOnlyTransport(self.t), TOKEN, writer=self.w,
                                audit_log=str(self.log))
        self.c = TestClient(app, base_url="http://127.0.0.1:8765")
        self.h = {"X-Plain-Token": TOKEN}

    def plan(self, **kw):
        body = dict({"tool": "mpnn", "params": {"pdb": "/hpc/x/t.pdb", "chains": "A"}}, **kw)
        return self.c.post("/api/runs/plan", headers=self.h, json=body).json()

    def send(self, **body):
        return self.c.post("/api/runs", headers=self.h, json=body)

    def test_plan_then_submit_sends_the_reviewed_script(self):
        p = self.plan(label="demo")
        self.assertTrue(p["can_submit"])
        r = self.send(plan_token=p["plan_token"], confirm="true")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["job_id"], "123456")
        self.assertEqual(self.w.calls[-1][2], p["script"])

    def test_a_token_from_nowhere_is_refused(self):
        r = self.send(plan_token="a" * 64, confirm="true")
        self.assertEqual((r.status_code, r.json()["code"]), (409, "no_such_plan"))
        self.assertEqual(self.w.calls, [])

    def test_submitting_with_no_token_at_all_is_refused(self):
        self.plan()
        r = self.send(confirm="true")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.w.calls, [])

    def test_a_stale_token_cannot_ride_a_newer_plan(self):
        """Two plans of different parameter sets: the first token must not send the second script."""
        a = self.plan(label="one")
        b = self.plan(label="two", params={"pdb": "/hpc/x/t.pdb", "chains": "A", "num_seqs": "64"})
        self.assertNotEqual(a["plan_token"], b["plan_token"])
        self.send(plan_token=a["plan_token"], confirm="true")
        self.assertEqual(self.w.calls[-1][2], a["script"])
        self.assertNotIn("--num_seq_per_target 64", self.w.calls[-1][2])

    def test_the_same_token_twice_does_not_queue_two_jobs(self):
        p = self.plan()
        first = self.send(plan_token=p["plan_token"], confirm="true").json()
        again = self.send(plan_token=p["plan_token"], confirm="true").json()
        self.assertEqual(again["job_id"], first["job_id"])
        self.assertFalse(again["submitted"])
        self.assertEqual(sum(1 for c in self.w.calls if c[0] == "send"), 1)

    def test_a_plan_needing_confirmation_is_refused_without_the_flag(self):
        from test_plan import NODES
        self.t.responses["p_info"] = ("SPACE|10485760|/hpc/group\n" + NODES +
                                      "P|/hpc/x/t.pdb|file|4096\n")          # low space: confirm required
        p = self.plan()
        self.assertTrue(p["confirm_required"])
        r = self.send(plan_token=p["plan_token"])
        self.assertEqual((r.status_code, r.json()["code"]), (428, "confirmation_required"))
        self.assertEqual(self.w.calls, [])
        self.assertEqual(self.send(plan_token=p["plan_token"], confirm="true").status_code, 200)

    def test_the_suite_never_writes_the_kit_audit_log(self):
        """The audit log is a record of real submissions. A test run that appended to it would put
        entries there for jobs that never existed, which is how a log stops being evidence."""
        from plain import core as pcore
        kit_log = pcore.ROOT / "audit.log"
        before = kit_log.read_text(encoding="utf-8") if kit_log.exists() else None
        p = self.plan()
        self.send(plan_token=p["plan_token"], confirm="true")
        after = kit_log.read_text(encoding="utf-8") if kit_log.exists() else None
        self.assertEqual(before, after)
        self.assertIn("123456", self.log.read_text(encoding="utf-8"), "it logged to its own file")

    def test_the_submit_route_still_needs_the_session_token(self):
        p = self.plan()
        r = self.c.post("/api/runs", json={"plan_token": p["plan_token"], "confirm": "true"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.w.calls, [])

    def test_a_cross_origin_submit_is_refused(self):
        p = self.plan()
        r = self.c.post("/api/runs", headers=dict(self.h, Origin="https://evil.example"),
                        json={"plan_token": p["plan_token"], "confirm": "true"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.w.calls, [])


@unittest.skipIf(TestClient is None, "fastapi not installed")
class OutputRouteTests(unittest.TestCase):
    """Outputs, fetch, metrics, rerun and cancel: steps 6 and 7, with fake writer and fetcher."""

    def setUp(self):
        import json, tempfile
        from plain import outputs as pout, submit as psub
        from test_outputs import FASTA, LISTING, RUN
        self.RUN, self.LISTING = RUN, LISTING
        prof = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
        self.t = FakeTransport({"find": LISTING, "squeue -h -j": "", "plain.json": "NO_SPEC\n"})
        self.w, self.f = psub.FakeWriter(), pout.FakeFetcher()
        self.log = Path(tempfile.mkdtemp()) / "audit.log"
        self.dest = Path(tempfile.mkdtemp())
        app = server.create_app(prof, ReadOnlyTransport(self.t), TOKEN, writer=self.w,
                                audit_log=str(self.log), fetcher=self.f, outputs_dir=str(self.dest))
        self.c = TestClient(app, base_url="http://127.0.0.1:8765")
        self.h = {"X-Plain-Token": TOKEN}
        self.fasta = FASTA

    def test_outputs_are_listed_with_sizes_and_cached(self):
        j = self.c.get("/api/runs/%s/outputs" % self.RUN, headers=self.h).json()
        self.assertEqual(len(j["files"]), 3)
        self.assertEqual(j["total_bytes"], 124608)
        self.c.get("/api/runs/%s/outputs" % self.RUN, headers=self.h)
        self.assertEqual(sum("find" in (s or "") for _c, s in self.t.calls), 1)

    def test_a_bad_run_id_is_refused_before_the_cluster(self):
        n = len(self.t.calls)
        r = self.c.get("/api/runs/..%2Fetc/outputs", headers=self.h)
        self.assertIn(r.status_code, (400, 404))
        self.assertEqual(len(self.t.calls), n)

    def test_fetch_downloads_only_what_was_asked_for(self):
        self.c.get("/api/runs/%s/outputs" % self.RUN, headers=self.h)
        r = self.c.post("/api/runs/%s/fetch" % self.RUN, headers=self.h, json={"paths": ["seqs/tnf.fa"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([g["path"] for g in r.json()["fetched"]], ["seqs/tnf.fa"])
        self.assertEqual(len(self.f.calls), 1)

    def test_fetch_refuses_a_path_the_listing_does_not_have(self):
        self.c.get("/api/runs/%s/outputs" % self.RUN, headers=self.h)
        r = self.c.post("/api/runs/%s/fetch" % self.RUN, headers=self.h,
                        json={"paths": ["../../job.sbatch"]})
        self.assertEqual((r.status_code, r.json()["code"]), (400, "unknown_path"))
        self.assertEqual(self.f.calls, [])

    def test_a_big_fetch_answers_413_until_it_is_confirmed(self):
        from test_outputs import OUT
        self.t.responses["find"] = "F|%d|1.0|%s/huge.cif\nN|1\n" % (400 * 1024 * 1024, OUT)
        self.c.post("/api/refresh", headers=self.h)
        self.c.get("/api/runs/%s/outputs" % self.RUN, headers=self.h)
        r = self.c.post("/api/runs/%s/fetch" % self.RUN, headers=self.h, json={"paths": ["huge.cif"]})
        self.assertEqual((r.status_code, r.json()["code"]), (413, "too_big"))
        ok = self.c.post("/api/runs/%s/fetch" % self.RUN, headers=self.h,
                         json={"paths": ["huge.cif"], "allow_big": "true"})
        self.assertEqual(ok.status_code, 200)

    def test_metrics_read_only_what_was_downloaded_and_never_the_cluster(self):
        folder = self.dest / self.RUN / "seqs"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "t.fa").write_text(self.fasta, encoding="utf-8")
        n = len(self.t.calls)
        j = self.c.get("/api/runs/%s/metrics" % self.RUN, headers=self.h).json()
        self.assertTrue(j["downloaded"])
        self.assertEqual(len(j["sequences"]), 2)
        self.assertIn("his", j["columns"])
        self.assertEqual(len(self.t.calls), n, "metrics must not call the cluster")

    def test_the_suite_never_downloads_into_the_kit_outputs_folder(self):
        """Same rule as the audit log: `outputs/` is this person's real downloads, and a test run
        leaving invented files there is indistinguishable from a real fetch afterwards."""
        from plain import core as pcore
        kit = pcore.ROOT / "outputs"
        before = sorted(p.name for p in kit.iterdir()) if kit.is_dir() else []
        self.c.get("/api/runs/%s/outputs" % self.RUN, headers=self.h)
        self.c.post("/api/runs/%s/fetch" % self.RUN, headers=self.h, json={"paths": ["seqs/tnf.fa"]})
        after = sorted(p.name for p in kit.iterdir()) if kit.is_dir() else []
        self.assertEqual(before, after)
        self.assertTrue((self.dest / self.RUN / "seqs" / "tnf.fa").is_file())

    def test_metrics_for_a_run_with_nothing_downloaded_says_so(self):
        j = self.c.get("/api/runs/%s/metrics" % self.RUN, headers=self.h).json()
        self.assertFalse(j["downloaded"])
        self.assertEqual(j["sequences"], [])

    def test_rerun_reports_a_missing_spec_instead_of_guessing(self):
        j = self.c.get("/api/runs/%s/rerun" % self.RUN, headers=self.h).json()
        self.assertFalse(j["found"])

    def test_cancel_refuses_a_job_squeue_does_not_show(self):
        r = self.c.post("/api/runs/%s/cancel" % self.RUN, headers=self.h, json={"job_id": "62110609"})
        self.assertEqual((r.status_code, r.json()["code"]), (409, "not_cancellable"))
        self.assertEqual(self.w.calls, [])

    def test_cancel_acts_on_a_live_job_of_mine(self):
        self.t.responses["squeue -h -j"] = "62110609|RUNNING|plain_mpnn|common\n"
        r = self.c.post("/api/runs/%s/cancel" % self.RUN, headers=self.h, json={"job_id": "62110609"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.w.calls, [("cancel", "62110609")])

    def test_a_read_only_console_can_download_but_not_cancel(self):
        import json
        prof = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
        c = TestClient(server.create_app(prof, ReadOnlyTransport(self.t), TOKEN, writer=None,
                                         fetcher=self.f, outputs_dir=str(self.dest)),
                       base_url="http://127.0.0.1:8765")
        c.get("/api/runs/%s/outputs" % self.RUN, headers=self.h)
        self.assertEqual(c.post("/api/runs/%s/fetch" % self.RUN, headers=self.h,
                                json={"paths": ["seqs/tnf.fa"]}).status_code, 200)
        self.assertEqual(c.post("/api/runs/%s/cancel" % self.RUN, headers=self.h,
                                json={"job_id": "1"}).status_code, 403)


class PageTests(unittest.TestCase):
    """The page is one file with no test runner of its own, so what it PROMISES is pinned here.

    A page that describes a capability it no longer has is the failure these catch: the note on the
    New run tab went on claiming that submitting did not exist for two steps after it did.
    """

    PAGE = (ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")

    def test_the_page_does_not_deny_something_it_can_now_do(self):
        for stale in ("does not exist yet", "This page cannot send"):
            self.assertNotIn(stale, self.PAGE, "the page still denies what it can do: %r" % stale)

    def test_the_run_drawer_offers_every_pane(self):
        self.assertIn('[["log", "Log"], ["script", "Script"], ["outputs", "Outputs"], ["results", "Results"]]',
                      self.PAGE, "the drawer's tab list is not the four panes any more")
        for route in ('"/outputs"', '"/metrics"', '"/rerun"', '"/cancel"', '"/fetch"'):
            self.assertIn(route, self.PAGE)

    def test_the_read_only_pill_starts_hidden_and_waits_for_the_server(self):
        """It is a claim about this server, and /api/me is the only thing that knows whether it holds."""
        self.assertRegex(self.PAGE, r'id="romode"[^>]*hidden')
        self.assertIn("m.read_only", self.PAGE)

    def test_a_tool_that_cannot_run_says_what_to_do_and_not_only_which_path_failed(self):
        """"blocked, NOACCESS /hpc/home/xyz12/.local/..." is a diagnosis for whoever built the kit.
        The advice is the part a lab member can act on, so the card leads with it, and the new-run
        form warns before the fields rather than after the preflight refuses them."""
        self.assertIn("adviceHTML(h[t.name] && h[t.name].advice", self.PAGE, "the tool card dropped the advice")
        self.assertIn("acc.advice", self.PAGE, "the new-run form does not warn about the chosen tool")
        self.assertNotIn("Why blocked: ", self.PAGE, "that label belonged to the old raw-problem panel")

    def test_the_pipeline_tab_is_wired_to_every_route_it_needs(self):
        """A tab that renders but asks nothing looks identical to a tab that works, until you use it."""
        self.assertRegex(self.PAGE, r'id="tab-pipeline"')
        for route in ('"/api/brief"', '"/api/brief/apply"', '"/api/presets"', '"/api/presets/expand"',
                      '"/api/chain/links"', '"/api/chain/plan"', '"/api/chain"',
                      '"/api/pipeline/catalogue"', '"/api/pipeline/flow"', '"/api/pipeline/build"'):
            self.assertIn(route, self.PAGE, "the Pipeline tab never calls %s" % route)
        # Derived from the tab bar rather than quoting the list: a new tab used to mean editing a
        # literal here, and a literal that has to be edited is a literal that gets forgotten.
        tabs = re.findall(r'id="tab-([a-z]+)"', self.PAGE)
        self.assertIn("pipeline", tabs)
        known = self.PAGE.split("function setView(v) {")[1].split("setView")[0]
        for tab in tabs:
            self.assertIn('"%s"' % tab, known, "setView does not know the %s tab" % tab)

    def test_the_check_builds_before_it_plans(self):
        """Found by a test that asked whether the tab calls every route it needs: it did not call
        /api/pipeline/build, so a filter added BY HAND was planned with no hotspots while the same
        filter arriving from a preset had them. The translation has to happen on both paths."""
        fn = self.PAGE.split("function doChainPlan() {")[1].split("\n}")[0]
        self.assertLess(fn.index('"/api/pipeline/build"'), fn.index('"/api/chain/plan"'),
                        "the pipeline is planned before it is built")
        self.assertIn("if (!b.ok)", fn, "a build that failed must not be planned anyway")

    def test_an_edit_to_the_pipeline_asks_the_server_what_it_now_means(self):
        """Nothing about the graph is worked out in the page: what joins two steps, what else could
        fill one, what fits in a gap. Two implementations of that rule would disagree the first time
        a link was added, and the page's copy is the one nobody would think to update."""
        self.assertIn('"/api/pipeline/flow"', self.PAGE)
        for fn in ("function insertStep(", "function removeStep(", "function swapTool("):
            body = self.PAGE.split(fn)[1].split("\n}")[0]
            self.assertIn("refreshFlow()", body, "%s leaves the flowchart stale" % fn)

    def test_a_refused_insertion_is_shown_with_its_reason_rather_than_hidden(self):
        """The kit's own rule, in the one place a person meets it: a position that is not offered
        and one that is offered and quietly does nothing look identical from a form."""
        gap = self.PAGE.split("function gapHTML(")[1].split("\n}")[0]
        self.assertIn("disabled", gap)
        self.assertIn('title="' + "' + esc(x.why)", gap)

    def test_a_steps_parents_survive_an_insertion(self):
        """An explicit parent is an index into the list, so inserting a step moves it. The
        dual-target pipeline is built on explicit parents, and losing them silently would turn it
        into a linear chain folding against one target twice."""
        self.assertIn("function reindexAfter(", self.PAGE)
        body = self.PAGE.split("function insertStep(")[1].split("\n}")[0]
        self.assertIn("reindexAfter(1, pos)", body)

    def test_the_check_button_does_not_live_inside_the_add_stage_row(self):
        """esmfold2 has no follower, so the add row disappears on the commonest chain there is. The
        first version lost the "Check the cluster" button with it, and the tab looked finished."""
        self.assertIn("function planButtonHTML()", self.PAGE)
        self.assertIn("addStageHTML() + planButtonHTML()", self.PAGE)

    def test_a_tab_whose_data_is_already_loaded_still_draws_itself(self):
        """The bug this is here for: the New run tab only rendered inside `if (!S.schema)`, so after
        the Pipeline tab (which loads the same schema) it sat on "Loading the tool catalogue" for ever,
        with everything it needed already in memory. A lazy FETCH is right; a lazy render is not."""
        new_tab = self.PAGE.split('if (v === "new") {')[1].split("\n  }")[0]
        self.assertIn("renderPick(); renderForm(); renderViewer();", new_tab.split("if (!S.health)")[1],
                      "setView draws the New run tab only when it had to fetch something")
        pipe = self.PAGE.split("function loadPipeline() {")[1].split("\n}")[0]
        self.assertIn("renderPipeline();", pipe.split("pipeline/catalogue")[1],
                      "loadPipeline draws only from its fetch callbacks")

    def test_the_structure_viewer_serves_the_brief_as_well_as_a_tool(self):
        """The whole point of the brief is that hotspots are written ONCE for every generator, and
        until 2026-11-22 that was the one panel where they could not be picked off the structure:
        renderViewer read S.schema.tools[S.newTool].params, wrote into S.values and drew into
        #nview. The difference between the two panels is where the fields are declared and where
        the values live, so it is one object and not a second viewer."""
        self.assertIn('id="dview"', self.PAGE, "the Pipeline tab has a box to draw into")
        self.assertIn("function newCtx()", self.PAGE)
        self.assertIn("function briefCtx()", self.PAGE)
        self.assertIn("renderViewer(briefCtx());", self.PAGE)
        body = self.PAGE.split("function roleField(role) {")[1].split("\n}")[0]
        self.assertNotIn("S.newTool", body,
                         "roleField goes through the context, or the brief gets the tool's fields")
        self.assertIn("fieldsOf(c.decl(), role)", body)

    def test_one_set_of_viewer_handlers_for_both_boxes(self):
        """A click on a chip and a change of chain are the same code in both panels. Two copies
        would be two behaviours, and the second one is always the one nobody tries."""
        self.assertIn('["nview", "dview"].forEach(', self.PAGE)
        self.assertEqual(self.PAGE.count("function viewClick(e)"), 1)
        self.assertEqual(self.PAGE.count("function viewChange(e)"), 1)

    def test_the_brief_keeps_both_directions_in_step(self):
        """The panel says so in its own text: "every field stays editable by hand, and the two
        directions stay in step". The New run form does it in onFormChange; the Pipeline tab
        recorded the value and left the old residues drawn, which is a picture of the wrong ones."""
        self.assertIn("function briefToViewer(", self.PAGE)
        # EVERY handler that writes a brief field, not just the first one the file happens to hold.
        # There are two now (the Pipeline tab and the Configs tab, which share one brief object),
        # and the second one was written without this line.
        parts = self.PAGE.split("if (ds.b) {")[1:]
        self.assertGreaterEqual(len(parts), 2)
        for i, part in enumerate(parts):
            self.assertIn("briefToViewer(ds.b, el.value)", part.split("} else")[0],
                          "brief handler %d records the value and leaves the old drawing" % i)

    def test_a_re_render_does_not_throw_the_loaded_structure_away(self):
        """The Pipeline tab re-renders after every keystroke in a step's parameters, because a
        step's description is built from them. A viewer that reloaded the target each time would be
        one nobody uses, so the panel is rebuilt only when its SHAPE changes: which panel, and
        which fields a click can write into. The path is not part of that: loading is a button."""
        self.assertIn("function viewerShape()", self.PAGE)
        body = self.PAGE.split("function renderViewer(ctx) {")[1].split("\n}")[0]
        self.assertIn("if (shape === S.vshape && box.innerHTML) {", body)
        self.assertIn("S.viewer = null; S.struct = null; S.range = null;", body,
                      "and a real change still starts from nothing")

    def test_a_rebuilt_panel_does_not_cost_a_second_read(self):
        """The panel name is part of the viewer's shape, so moving between New run and Pipeline
        rebuilds it, and the first version of that lost the loaded structure: the person pressed
        Load again to see the same file. The memo is keyed by PATH rather than by panel, because
        it is the same file in either one, which also covers switching tools on the New run form."""
        self.assertIn("vmemo: {}", self.PAGE, "the memo is part of the state, not a global")
        self.assertIn("S.vmemo[path] = a[0];", self.PAGE)
        self.assertIn("function restoreStructure()", self.PAGE)
        body = self.PAGE.split("function renderViewer(ctx) {")[1].split("\n}")[0]
        self.assertIn("restoreStructure();", body, "a rebuild ends by drawing what it already has")

    def test_pressing_load_always_re_reads(self):
        """The division is the point: a rebuild restores what was on screen, and a deliberate
        press goes back to disk. A memo consulted by loadStructure would show a file from memory
        after it changed, which is the one failure mode worth avoiding here."""
        body = self.PAGE.split("function loadStructure() {")[1].split("\n}")[0]
        self.assertIn('call("/api/structure?path="', body)
        self.assertNotIn("if (S.vmemo[path])", body)

    def test_one_place_puts_a_structure_on_screen(self):
        """A fresh read and a restored one filled the chain list and the info line separately once,
        which is how two code paths drift. showStructure is both."""
        self.assertEqual(self.PAGE.count("function showStructure("), 1)
        self.assertEqual(self.PAGE.count('sel.innerHTML = \'<option value="">all chains</option>\''), 1)

    def test_a_structure_field_can_be_filled_from_an_accession(self):
        """And only a structure field: a PDB staged into an MSA or a FASTA parameter is a file of the
        wrong kind in a field that is only ever read as its own."""
        self.assertIn('sp.role === "structure"', self.PAGE)
        self.assertIn('"/api/target/fetch"', self.PAGE)
        self.assertIn("function doFetchTarget(panel, fieldId)", self.PAGE)
        # One implementation, and a call from every panel that has a form. Derived both ways: one
        # definition of each half, and one call site per panel, named rather than counted.
        self.assertEqual(self.PAGE.count("function doFetchTarget("), 1)
        self.assertEqual(self.PAGE.count("function fetchClick("), 1)
        for panel in ('$("nform")', '$("view-pipeline")', '$("view-configs")'):
            self.assertIn("fetchClick(e, %s)" % panel, self.PAGE,
                          "%s has a form and no accession fetch" % panel)
        self.assertIn("solvent_only", self.PAGE, "a water chain must not be offered as the target")

    def test_no_two_forms_share_one_namespace(self):
        """The brief, a chain stage, a tool's parameters, the shared config settings and one config
        file are five forms on one page. They dispatch on the data attribute, so two forms sharing
        a namespace would write into each other's state. Read off the call sites rather than
        quoting them: this test used to name three forms and broke when `fieldHTML` grew an
        argument, which says nothing about namespaces."""
        seen = {}
        for args in self._field_calls():
            where, ns = args[2], args[4]
            self.assertTrue(ns.startswith('"'), "fieldHTML called with a computed namespace: %r" % ns)
            self.assertEqual(seen.setdefault(ns, where), where,
                             "%s and %s are two different stores under the namespace %s"
                             % (seen[ns], where, ns))
        self.assertGreaterEqual(len(seen), 5, "a form stopped passing its own namespace: %r" % seen)
        self.assertEqual(len(set(seen.values())), len(seen),
                         "one store is read under two namespaces: %r" % seen)
        self.assertIn('ns = ns || "p";', self.PAGE)

    def _field_calls(self):
        """Every `fieldHTML(...)` call, as a list of its top-level arguments."""
        out = []
        for m in re.finditer(r"fieldHTML\(", self.PAGE):
            i, depth, args, cur = m.end(), 1, [], ""
            while depth:
                ch = self.PAGE[i]
                if ch in "([":
                    depth += 1
                elif ch in ")]":
                    depth -= 1
                    if not depth:
                        break
                if depth == 1 and ch == ",":
                    args.append(cur.strip()); cur = ""
                else:
                    cur += ch
                i += 1
            args.append(cur.strip())
            if args[0] != "name":                       # skip the declaration itself
                out.append(args)
        self.assertGreaterEqual(len(out), 8)
        return out

    def test_a_field_name_never_reaches_an_attribute_unescaped(self):
        """A field name used to come only from this repo's source, so `id="' + id + '"` was
        harmless. The derived config builder makes one key of a JSON file into a field name, and
        that file can come from a shared cluster directory nobody here owns, so the name now
        reaches `id=` and `for=` as untrusted content. The page carries the session token, which
        authorises submitting a job, so an injected handler is not a cosmetic problem.

        Derived rather than counting the five call sites that existed when this was written: a
        sixth added later is exactly the one nobody would remember to escape. `plain/configs.py`
        refuses such a key as well; this pins the half that lives here."""
        body = self.PAGE.split("function fieldHTML(")[1].split("\nfunction ")[0]
        opener = '="' + "'" + " + "
        raw = []
        for part in body.split(opener)[1:]:
            expr = re.match(r"[A-Za-z_$][\w.$]*", part)
            expr = expr.group(0) if expr else part[:24]
            if expr in ("id", "name"):
                raw.append(expr)
        self.assertEqual(raw, [], "fieldHTML writes %s into an attribute without esc()" % raw)
        # And the escaping has to be real: esc must cover the quote that closes an attribute.
        self.assertIn('replace(/[&<>"\']/g', self.PAGE,
                      "esc() does not escape the characters that break out of an attribute")

    def test_the_page_shows_the_servers_sentences_and_writes_none_of_its_own(self):
        """Two screens explaining the same failure differently send the person to ask which is right.
        Every word comes from plain/advice.py; the page only marks up `code` spans."""
        for invented in ("chmod 711", "setup_profile.py --netid", "maintenance/create"):
            self.assertNotIn(invented, self.PAGE, "the page is writing its own advice: %r" % invented)
        self.assertIn('esc(s).replace(/`([^`]+)`/g, "<code>$1</code>")', self.PAGE,
                      "mark() must escape before it marks up, or a path could carry HTML into the page")


if __name__ == "__main__":
    unittest.main()

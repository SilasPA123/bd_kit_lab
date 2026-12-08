"""Tests for demo mode: plain/demo.py and the --demo server.

Demo mode exists so the console can be tried out with no cluster. That makes two things worth
pinning, and they pull in opposite directions:

- It has to actually work. Every read route must answer, through its real code, from the fixtures:
  a demo that 500s on the outputs page is worse than no demo.
- It must never be mistaken for the cluster. So: `/api/me` says `demo`, the page has a banner that
  cannot be dismissed, every fixture text says so in its own first line, and submitting and
  cancelling are impossible rather than merely discouraged.

Nothing here touches a cluster, and that is asserted rather than assumed: `plain.core.ssh` is
replaced with something that fails the test if it is ever called.

    python -m unittest discover -s tests/unit -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import api, core, demo, metrics                                # noqa: E402

PROF = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
PAGE = (ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8")
SERVER = (ROOT / "ui" / "server.py").read_text(encoding="utf-8")


def server_source(name):
    """The text of one top-level function of ui/server.py, WITHOUT importing it.

    Asserting on the source needs the source, not the module, and importing ui.server pulls in
    fastapi. Two tests here used inspect.getsource and so errored, rather than skipped, on a
    machine without the console's venv, which reads exactly like a real failure (2026-11-22).
    """
    nl = chr(10)
    start = SERVER.index(nl + "def %s(" % name) + 1
    rest = SERVER[start:]
    ends = [i for i in (rest.find(nl + "def "), rest.find(nl + "if __name__")) if i > 0]
    return rest[: min(ends)] if ends else rest


class FixtureTests(unittest.TestCase):
    """The fixtures themselves, with no server involved."""

    def setUp(self):
        self.t = demo.DemoTransport(PROF)

    def test_every_fixture_run_id_is_a_valid_run_id(self):
        """A fixture id that the real validator rejects would make the log and outputs routes 400,
        which looks like a bug in the route rather than in the fixture."""
        self.assertTrue(self.t.runs)
        for run_id in self.t.runs:
            self.assertTrue(api.RUN_ID_RE.match(run_id), run_id)

    def test_the_job_list_parses_into_runs_plus_the_two_rows_that_are_not_runs(self):
        runs = api.list_runs(PROF, self.t, days=30)
        kinds = {}
        for r in runs:
            kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
        self.assertEqual(kinds.get("run"), len(demo._RUNS))
        self.assertEqual(kinds.get("maintenance"), 1, "an install job is shown, with no toolbox log")
        self.assertEqual(kinds.get("external"), 1, "somebody's own campaign is shown too")
        self.assertEqual(runs[0]["run_id"], max(self.t.runs, key=lambda k: k), "newest first")

    def test_one_of_each_state_the_page_renders(self):
        states = set(r["state"] for r in api.list_runs(PROF, self.t, days=30))
        for want in ("COMPLETED", "RUNNING", "PENDING", "FAILED", "TIMEOUT", "CANCELLED"):
            self.assertIn(want, states, want)

    def test_health_is_not_a_wall_of_green(self):
        """A demo where everything is ok never shows what the page looks like when something is not."""
        h = api.health(PROF, self.t)
        got = set(t["status"] for t in h["tools"].values())
        self.assertIn("ok", got)
        self.assertTrue(got - {"ok"}, "some tool must be missing or blocked: %r" % (got,))

    def test_the_made_up_owner_of_a_blocked_path_says_it_is_made_up(self):
        """The demo fakes one blocked tool so the page can show its advice. That advice reads "ask
        <owner>, who owns <path>, to let your account in (`chmod 711`)", and the path in it is a real
        one out of the profile, so the sentence travels out of the demo looking like an errand. It
        happened: someone read it and went looking for the account. The name has to carry the caveat."""
        h = api.health(PROF, self.t)
        blocked = [t for t in h["tools"].values() if t["status"] == "blocked"]
        self.assertTrue(blocked, "the demo must still fake one blocked tool")
        for t in blocked:
            action = (t.get("advice") or {}).get("action", "")
            if "ask " not in action:
                continue                                  # a self-fix branch has no owner to name
            self.assertIn(demo.DEMO_OWNER, action)
            self.assertIn("not_a_real_account", action,
                          "api.health sanitises the owner to a username charset, so the caveat has "
                          "to survive that: no spaces, no parentheses")

    def test_a_pending_job_has_no_log_rather_than_an_empty_one(self):
        """"found: false" and "found: true with empty text" look the same on screen and are not."""
        pending = [r for r in self.t.runs.values() if r["state"] == "PENDING"][0]
        done = [r for r in self.t.runs.values() if r["state"] == "COMPLETED"][0]
        self.assertFalse(api.tail_log(PROF, self.t, pending["run_id"])["found"])
        self.assertTrue(api.tail_log(PROF, self.t, done["run_id"])["found"])

    def test_every_fixture_text_says_it_is_a_fixture(self):
        """The one way this feature could do harm is a fixture read as evidence. So the log, the
        script and every downloaded file carry the notice in their own text, not only in the page."""
        done = [r for r in self.t.runs.values() if r["state"] == "COMPLETED"][0]
        self.assertIn(demo.NOTE, api.tail_log(PROF, self.t, done["run_id"])["log"])
        self.assertIn(demo.NOTE, api.run_script(PROF, self.t, done["run_id"])["script"])
        for name in ("x.fa", "x_confidences.json", "x.csv", "x.pdb", "x.cif", "x.weird"):
            self.assertIn("DEMO", demo.fixture_file(name).upper(), name)

    def test_an_unknown_run_is_refused_the_way_the_cluster_would(self):
        """Not every id the page can ask about is a fixture: the answer must be "not there", not a
        fixture belonging to another run."""
        other = "20200101_000000_rfd3"
        self.assertFalse(api.tail_log(PROF, self.t, other)["found"])
        self.assertFalse(api.run_script(PROF, self.t, other)["found"])

    def test_an_unknown_command_is_empty_output_and_not_a_crash(self):
        r = self.t.run("uptime")
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_the_demo_fetcher_writes_the_real_formats_so_the_parsers_run_for_real(self):
        """The metrics view parses what has been downloaded. A placeholder would demo an empty table,
        so the fixtures are in ProteinMPNN and AF3 format and `metrics.collect` reads them."""
        tmp = Path(tempfile.mkdtemp())
        f = demo.DemoFetcher()
        f.get("/x/out/seqs/RFD_0.fa", tmp / "seqs" / "RFD_0.fa")
        f.get("/x/out/RFD_0_seq1_summary_confidences.json", tmp / "RFD_0_seq1_summary_confidences.json")
        got = metrics.collect(tmp)
        self.assertTrue(got["sequences"], "the fasta fixture must parse as sequences")
        self.assertTrue(got["scored"], "the confidences fixture must parse as a scored row")

    def test_the_local_directories_are_the_demos_own(self):
        """A fixture file named after today's date and a real tool, sitting among real staged inputs
        or real downloads, is the kind of thing nobody untangles later."""
        self.assertEqual(demo.staging_dir().parent, ROOT / "uploads")
        self.assertNotEqual(demo.staging_dir(), ROOT / "uploads")
        self.assertEqual(demo.outputs_dir().parent, ROOT / "outputs")
        self.assertNotEqual(demo.outputs_dir(), ROOT / "outputs")

    def test_a_demo_starts_with_no_profile_at_all(self):
        """`cluster_profile.json` is written by the setup, so a fresh clone has none. Refusing to
        start without one would shut the door on exactly the person who wants a look first."""
        p = demo.profile(cluster=Path(tempfile.mkdtemp()) / "nothing.json")
        self.assertEqual(p["ssh"]["user"], demo.DEMO_USER)
        text = json.dumps(p)
        self.assertNotIn("__NETID__", text, "the lab profile's placeholders must be filled in")
        self.assertNotIn("__WORKDIR__", text)
        # And it has to be a profile the rest of the code can use, not just valid JSON.
        self.assertTrue(demo.DemoTransport(p).runs)
        self.assertTrue(api.list_runs(p, demo.DemoTransport(p), days=30))

    def test_the_launchers_let_demo_past_the_setup_gate(self):
        """Both launchers refuse to start without a profile. Demo mode has to be the exception, or
        the flag is unreachable for the person it is for."""
        bat = (ROOT / "Plain Console.bat").read_text(encoding="utf-8", errors="replace")
        sh = (ROOT / "plain-console.sh").read_text(encoding="utf-8")
        self.assertIn('findstr /C:"--demo"', bat)
        self.assertIn('if "%DEMO%"=="yes" goto :haveprofile', bat)
        self.assertIn('[ "$arg" = "--demo" ] && DEMO=yes', sh)
        self.assertIn('if [ "$DEMO" = no ] && [ ! -f cluster_profile.json ]', sh)

    def test_the_demo_server_is_the_one_that_uses_them(self):
        src = server_source("main")
        self.assertIn("demo_mod.staging_dir()", src)
        self.assertIn("demo_mod.outputs_dir()", src)


class ServerTests(unittest.TestCase):
    """The --demo server, through the real app, with no cluster reachable."""

    def setUp(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:                                     # pragma: no cover
            self.skipTest("the console's venv is not in use; see tests/run_tests.py")
        from ui import server
        self.tmp = Path(tempfile.mkdtemp())
        self.H = {"x-plain-token": "tok", "host": "127.0.0.1"}
        self.transport = demo.DemoTransport(PROF)
        app = server.create_app(PROF, self.transport, "tok", demo=True, writer=None,
                                fetcher=demo.DemoFetcher(), audit_log=self.tmp / "audit.log",
                                outputs_dir=self.tmp / "out", uploads_dir=self.tmp / "stage")
        self.c = TestClient(app)
        # Proof rather than trust: if any route reached ssh, this fails the test instead of trying
        # to connect and timing out somewhere in the suite.
        self._real_ssh, core.ssh = core.ssh, self._no_ssh

    def tearDown(self):
        core.ssh = self._real_ssh

    @staticmethod
    def _no_ssh(*a, **k):
        raise AssertionError("demo mode must not reach ssh")

    def _one(self, state):
        return [r for r in self.transport.runs.values() if r["state"] == state][0]

    def test_the_server_says_it_is_a_demo(self):
        m = self.c.get("/api/me", headers=self.H).json()
        self.assertTrue(m["demo"])
        self.assertEqual(m["demo_note"], demo.NOTE)
        self.assertTrue(m["read_only"], "a demo cannot submit, so it is read-only too")

    def test_every_read_route_answers(self):
        done = self._one("COMPLETED")["run_id"]
        for path in ("/api/me", "/api/tools", "/api/schema", "/api/health", "/api/runs", "/api/queue",
                     "/api/files", "/api/runs/%s/log" % done, "/api/runs/%s/script" % done,
                     "/api/runs/%s/outputs" % done, "/api/runs/%s/metrics" % done,
                     "/api/runs/%s/rerun" % done):
            r = self.c.get(path, headers=self.H)
            self.assertEqual(r.status_code, 200, "%s -> %s %s" % (path, r.status_code, r.text[:120]))

    def test_the_rerun_button_fills_a_real_form(self):
        rfd3 = [r for r in self.transport.runs.values() if r["tool"] == "rfd3"][0]
        j = self.c.get("/api/runs/%s/rerun" % rfd3["run_id"], headers=self.H).json()
        self.assertTrue(j["found"])
        self.assertEqual(j["tool"], "rfd3")
        self.assertIn("contigs", j["params"])

    def test_a_plan_is_built_and_checked_without_a_cluster_and_cannot_be_submitted(self):
        """The point of demo mode: build a run, read the plan, see the script, submit nothing."""
        body = {"tool": "mpnn", "params": {"pdb": str(ROOT / "tests" / "tiny.pdb"), "chains": "A",
                                           "num_seqs": "2"}}
        prev = self.c.post("/api/preview", json=body, headers=self.H)
        self.assertEqual(prev.status_code, 200, prev.text[:200])
        self.assertIn("#SBATCH", prev.json()["script"], "the preview is the real renderer")
        plan = self.c.post("/api/runs/plan", json=body, headers=self.H)
        self.assertEqual(plan.status_code, 200, plan.text[:200])
        j = plan.json()
        self.assertFalse(j["submitted"])
        self.assertFalse(j["can_submit"], "demo mode has no writer, so the page must not offer Send")

    def test_submitting_is_refused_as_a_demo_and_not_as_read_only(self):
        """Both are true, but "read-only" sends somebody looking for a --read-only flag they did not
        pass. The refusal has to name the mode they are actually in."""
        r = self.c.post("/api/runs", json={"plan_token": "whatever"}, headers=self.H)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["code"], "demo_mode")
        self.assertIn("DEMO", r.json()["message"].upper())

    def test_cancelling_is_refused_too_even_for_a_fixture_job_that_looks_running(self):
        run = self._one("RUNNING")
        r = self.c.post("/api/runs/%s/cancel" % run["run_id"], json={"job_id": run["job_id"]},
                        headers=self.H)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["code"], "demo_mode")

    def test_downloading_writes_the_fixture_locally_and_the_metrics_view_then_has_rows(self):
        mpnn = [r for r in self.transport.runs.values() if r["tool"] == "mpnn"][0]
        listed = self.c.get("/api/runs/%s/outputs" % mpnn["run_id"], headers=self.H).json()
        self.assertTrue(listed["files"])
        fa = [f["path"] for f in listed["files"] if f["path"].endswith(".fa")]
        r = self.c.post("/api/runs/%s/fetch" % mpnn["run_id"], json={"paths": fa}, headers=self.H)
        self.assertEqual(r.status_code, 200, r.text[:200])
        met = self.c.get("/api/runs/%s/metrics" % mpnn["run_id"], headers=self.H).json()
        self.assertTrue(met["downloaded"])
        self.assertTrue(met["sequences"], "a demo download must give the metrics view something")

    def test_a_structure_inside_a_fixture_run_is_served_and_anything_else_is_not_found(self):
        rfd3 = [r for r in self.transport.runs.values() if r["tool"] == "rfd3"][0]
        ok = self.c.get("/api/structure", params={"path": rfd3["run_dir"] + "/out/RFD_0.pdb"},
                        headers=self.H)
        self.assertEqual(ok.status_code, 200, ok.text[:200])
        self.assertTrue(ok.json()["residues"])
        miss = self.c.get("/api/structure", params={"path": "/hpc/elsewhere/x.pdb"}, headers=self.H)
        self.assertEqual(miss.status_code, 404)

    def test_the_file_picker_works_in_demo_mode_because_it_is_local_anyway(self):
        r = self.c.post("/api/files", content=b"ATOM\nEND\n",
                        headers=dict(self.H, **{"x-plain-filename": "t.pdb"}))
        self.assertEqual(r.status_code, 200, r.text[:200])
        self.assertEqual(Path(r.json()["path"]).parent.resolve(), (self.tmp / "stage").resolve())


class PageTests(unittest.TestCase):
    """The banner. A server that serves fixtures without saying so is the only real risk here."""

    def test_the_page_has_a_banner_it_shows_only_when_the_server_says_demo(self):
        self.assertIn('id="demobar"', PAGE)
        self.assertIn("m.demo", PAGE)
        self.assertIn('$("demobar").hidden = false', PAGE)

    def test_the_banner_cannot_be_dismissed(self):
        """A warning with a close button stops being a warning the moment somebody closes it."""
        start = PAGE.index('id="demobar"')
        markup = PAGE[start:PAGE.index(">", PAGE.index("</div>", start))]
        for bad in ("<button", "onclick", "aria-label=\"close\""):
            self.assertNotIn(bad, markup.lower(), "the demo banner must have no way to close it")

    def test_the_page_does_not_blame_a_flag_nobody_passed(self):
        """Where the page explains why it cannot send, demo mode has to name demo mode. "read-only"
        is also true and sends the reader looking for a --read-only they never typed."""
        start = PAGE.index("has no way to send a job")
        around = PAGE[start - 800:start + 200]
        self.assertIn("S.demo", around)
        self.assertIn("--demo", around)

    def test_the_default_console_is_not_a_demo(self):
        """`--demo` has to be asked for: a console that quietly starts in demo mode would show a
        working-looking job list for a cluster nobody is connected to."""
        self.assertIn('"--demo", action="store_true"', server_source("build_parser"))
        self.assertIn("if a.demo:", server_source("main"))
        self.assertIn("demo=False", server_source("create_app").split('"""')[0],
                      "create_app must default to no demo, so only --demo can switch it on")


if __name__ == "__main__":
    unittest.main()

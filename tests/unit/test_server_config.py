"""The configuration section's four routes.

Nothing here touches a cluster. Building and saving a config are local writes, gated on the staging
directory the way `/api/files` and `/api/target/fetch` are, and for the same reason: the only thing
they write is a file on THIS machine. The one remote operation is loading a config kept on the
cluster, which goes through `structure.fetch` read-only, and the test for it asserts that a read
really is all it is.

What is pinned here is mostly what must NOT happen: the suite must not write into the kit's own
`uploads/`, a built file must not land outside the directory it was handed, a tool with no form must
refuse in words rather than guess a format, and a `--read-only` console must say so instead of
half-working.

    ui/.venv/Scripts/python tests/run_tests.py --strict
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import configs                                               # noqa: E402

PROF = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())

BRIEF = {"target": "/hpc/x/lov2.pdb", "target_chain": "A", "target_range": "403-546",
         "hotspots": "A522,A529,A536", "binder_len": "60-100", "num_designs": "8",
         "binder_name": "lov2test"}


class _NoCluster:
    def run(self, *a, **k):
        raise AssertionError("this test must not reach a cluster")


class _OneFile:
    """A transport that answers one `cat`, so loading a config FROM the cluster can be tested."""

    def __init__(self, text):
        self.text, self.calls = text, []

    def run(self, cmd, stdin=None, **k):
        self.calls.append((cmd, stdin))

        class R:
            returncode, stdout, stderr = 0, self.text, ""
        return R()


class ConfigRoutes(unittest.TestCase):

    def setUp(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:                                     # pragma: no cover
            self.skipTest("the console's venv is not in use; see tests/run_tests.py")
        from ui import server
        self.tmp = Path(tempfile.mkdtemp())
        self.server = server
        self.TestClient = TestClient
        self.H = {"x-plain-token": "tok", "host": "127.0.0.1"}

    def _client(self, staging=True, transport=None):
        app = self.server.create_app(
            PROF, transport or _NoCluster(), "tok",
            uploads_dir=(self.tmp / "stage") if staging else None,
            audit_log=self.tmp / "audit.log", outputs_dir=self.tmp / "out")
        return self.TestClient(app)

    # ------------------------------------------------------------------ catalogue

    def test_the_catalogue_says_what_each_config_file_is(self):
        c = self._client().get("/api/config/catalogue", headers=self.H).json()
        self.assertTrue(c["staging"])
        self.assertEqual(c["files"]["bindcraft.settings"]["mode"], "declared")
        self.assertEqual(c["files"]["bindcraft.advanced"]["mode"], "derived")
        self.assertEqual(c["files"]["rfd4.config"]["mode"], "none")
        self.assertIn("YAML", c["files"]["rfd4.config"]["note"])

    def test_the_shared_settings_belong_to_no_tool(self):
        """The whole design, from the page's side: the settings arrive keyed by the field's own
        name, with `where` saying which files use them. Nothing is keyed by tool, which is what
        lets the section keep its values when the generator changes."""
        c = self._client().get("/api/config/catalogue", headers=self.H).json()
        self.assertIn("is_non_loopy", c["settings"])
        where = c["settings"]["is_non_loopy"]["where"]
        self.assertEqual([(w["tool"], w["param"]) for w in where], [("rfd3", "spec")])
        self.assertEqual(c["settings"]["is_non_loopy"]["field"]["type"], "bool")

    def test_narrowing_to_the_tools_in_play(self):
        c = self._client().get("/api/config/catalogue?tools=rfd3", headers=self.H).json()
        self.assertEqual(list(c["files"]), ["rfd3.spec"])

    # ------------------------------------------------------------------ the form

    def test_a_form_comes_back_filled_from_the_brief_and_says_which_fields_those_were(self):
        r = self._client().post("/api/config/form", headers=self.H,
                                json={"tool": "rfd3", "param": "spec", "brief": BRIEF})
        got = r.json()
        self.assertEqual(got["mode"], "declared")
        self.assertEqual(got["values"]["contig"], "A403-546,/0,60-100")
        self.assertEqual(got["values"]["select_hotspots"], "A522,A529,A536")
        # The step must be able to show these as ANSWERED rather than ask again in a second
        # spelling, and that is what `brief_filled` is for.
        self.assertEqual(got["brief_filled"],
                         ["contig", "infer_ori_strategy", "input", "select_hotspots"])
        self.assertNotIn("is_non_loopy", got["brief_filled"])

    def test_the_shared_settings_reach_the_form_and_a_fact_cannot_be_overridden_through_them(self):
        r = self._client().post("/api/config/form", headers=self.H,
                                json={"tool": "rfd3", "param": "spec", "brief": BRIEF,
                                      "settings": {"is_non_loopy": "false", "contig": "WRONG"}})
        got = r.json()
        self.assertEqual(got["values"]["is_non_loopy"], "false")
        self.assertEqual(got["values"]["contig"], "A403-546,/0,60-100")

    def test_a_value_typed_on_the_file_wins_over_the_shared_setting(self):
        """The precedence the page depends on, pinned here because getting it wrong is invisible.

        An override is applied LAST, after the shared settings and after the brief. So the page must
        send only what was typed on this file, never the answer it got back: echoing the whole
        layered answer turns every default into a sticky override and makes the layering a no-op
        from the second request onwards. That was a real bug, found by setting a shared setting,
        closing the file and re-opening it to find the stale default had won.
        """
        r = self._client().post("/api/config/form", headers=self.H,
                                json={"tool": "bindcraft2", "param": "config", "brief": BRIEF,
                                      "settings": {"max_trajectories": "250"},
                                      "values": {"max_trajectories": "40"}})
        self.assertEqual(r.json()["values"]["max_trajectories"], "40")

    def test_a_second_target_row_is_drawn_once_it_has_a_value(self):
        c = self._client()
        base = {"tool": "bindcraft2", "param": "config", "brief": BRIEF}
        one = c.post("/api/config/form", headers=self.H, json=base).json()
        self.assertNotIn("targets.1.name", one["fields"])
        two = c.post("/api/config/form", headers=self.H,
                     json=dict(base, values={"targets.1.name": "lov2"})).json()
        self.assertIn("targets.1.target_path", two["fields"])
        self.assertEqual(two["fields"]["targets.1.target_path"]["role"], "structure")

    def test_a_file_with_no_form_refuses_and_says_why(self):
        r = self._client().post("/api/config/form", headers=self.H,
                                json={"tool": "rfd4", "param": "config"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["code"], "no_form")
        self.assertIn("YAML", r.json()["message"])

    # ------------------------------------------------------------------ load

    def test_a_config_pasted_as_text_opens_as_a_form(self):
        text = json.dumps({"spec_0": {"input": "x", "contig": "A1-10,/0,20-30",
                                      "is_non_loopy": True,
                                      "infer_ori_strategy": "com"}}) + "\n"
        got = self._client().post("/api/config/load", headers=self.H,
                                  json={"tool": "rfd3", "param": "spec", "text": text}).json()
        self.assertEqual(got["mode"], "declared")
        self.assertEqual(got["values"]["contig"], "A1-10,/0,20-30")

    def test_a_config_this_form_cannot_carry_keeps_every_key_instead(self):
        text = json.dumps({"spec_0": {"contig": "A1-10,/0,20-30", "partial_t": 10}}) + "\n"
        got = self._client().post("/api/config/load", headers=self.H,
                                  json={"tool": "rfd3", "param": "spec", "text": text}).json()
        self.assertEqual(got["mode"], "derived")
        self.assertIn("spec_0", got["fields"])

    def test_a_key_that_would_break_out_of_an_attribute_is_refused_by_the_ROUTE(self):
        """The guard is in `plain/configs.py`, but what matters is that it reaches the person as
        a 400 naming the key and not as a 500. A derived field name becomes an element id and a
        `for=` in the page, and the page holds the session token that authorises submitting a
        job, so a config file out of a shared directory is the one place file content reaches
        markup. The page escapes it too (test_server.py pins that half)."""
        text = json.dumps({'x" onmouseover="alert(1)': 1, "soft_iterations": 75}) + "\n"
        r = self._client().post("/api/config/load", headers=self.H,
                                json={"tool": "bindcraft", "param": "advanced", "text": text})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json()["code"], "not_a_config")
        self.assertIn("onmouseover", r.json()["message"], "the refusal does not name the key")

    def test_the_same_file_with_sane_keys_still_opens(self):
        """The guard has to be narrow enough that the lab's own files pass it."""
        text = json.dumps({"omit_AAs": "C", "soft_iterations": 75, "weights rg": 0.1}) + "\n"
        got = self._client().post("/api/config/load", headers=self.H,
                                  json={"tool": "bindcraft", "param": "advanced",
                                        "text": text}).json()
        self.assertEqual(got["mode"], "derived")
        self.assertEqual(got["values"]["weights rg"], "0.1")

    def test_a_config_kept_on_the_cluster_is_READ_and_nothing_more(self):
        t = _OneFile(json.dumps({"omit_AAs": "C", "soft_iterations": 75}) + "\n")
        got = self._client(transport=t).post(
            "/api/config/load", headers=self.H,
            json={"tool": "bindcraft", "param": "advanced",
                  "path": "/hpc/x/advanced_ctrl.json"}).json()
        self.assertEqual(got["mode"], "derived")
        self.assertEqual(got["values"]["soft_iterations"], "75")
        sent = "".join(s or "" for _c, s in t.calls)
        for verb in (">", "rm ", "mv ", "cp ", "chmod", "mkdir", "tee", "sbatch"):
            self.assertNotIn(verb, sent, "loading a config sent %r to the cluster" % verb)

    def test_a_structure_is_not_a_config(self):
        r = self._client().post("/api/config/load", headers=self.H,
                                json={"tool": "rfd3", "param": "spec", "path": "/hpc/x/t.pdb"})
        self.assertEqual(r.json()["code"], "bad_suffix")

    def test_a_file_that_is_not_json_refuses_with_a_hint(self):
        r = self._client().post("/api/config/load", headers=self.H,
                                json={"tool": "bindcraft", "param": "advanced",
                                      "text": "nothing: json\n"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("YAML", r.json()["hint"])

    # ------------------------------------------------------------------ build

    def test_building_writes_one_file_inside_the_staging_directory_and_shows_its_text(self):
        c = self._client()
        form = c.post("/api/config/form", headers=self.H,
                      json={"tool": "bindcraft", "param": "settings", "brief": BRIEF}).json()
        got = c.post("/api/config/build", headers=self.H,
                     json={"tool": "bindcraft", "param": "settings", "values": form["values"],
                           "name": "lov2test"}).json()
        self.assertTrue(got["ok"], got)
        path = Path(got["path"])
        self.assertEqual(path.parent.resolve(), (self.tmp / "stage").resolve())
        doc = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(doc["starting_pdb"], BRIEF["target"])
        self.assertEqual(doc["target_hotspot_residues"], "522,529,536")
        # Shown before it is used: the kit's rule, and the text comes back either way.
        self.assertEqual(got["text"], path.read_text(encoding="utf-8"))

    def test_runs_base_is_resolved_in_what_is_written(self):
        # bindcraft's settings carry an absolute cluster directory, and a brief is written before
        # anyone knows which profile will run it.
        c = self._client()
        form = c.post("/api/config/form", headers=self.H,
                      json={"tool": "bindcraft", "param": "settings", "brief": BRIEF}).json()
        self.assertIn("{runs_base}", form["values"]["design_path"])
        got = c.post("/api/config/build", headers=self.H,
                     json={"tool": "bindcraft", "param": "settings",
                           "values": form["values"]}).json()
        written = Path(got["path"]).read_text(encoding="utf-8")
        self.assertNotIn("{runs_base}", written)
        self.assertIn(PROF["runs"]["base_dir"].rstrip("/"), written)

    def test_a_build_with_problems_writes_nothing(self):
        c = self._client()
        got = c.post("/api/config/build", headers=self.H,
                     json={"tool": "bindcraft", "param": "settings",
                           "values": {"binder_name": "b"}}).json()
        self.assertFalse(got["ok"])
        self.assertIsNone(got["path"])
        self.assertTrue(got["problems"])
        self.assertEqual(list((self.tmp / "stage").glob("*")) if (self.tmp / "stage").is_dir()
                         else [], [])

    def test_a_read_only_console_refuses_to_build(self):
        r = self._client(staging=False).post(
            "/api/config/build", headers=self.H,
            json={"tool": "rfd3", "param": "spec", "values": {"contig": "A1-10,/0,20-30"}})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["code"], "no_staging")

    def test_the_routes_still_need_the_session_token(self):
        c = self._client()
        for path in ("/api/config/catalogue", "/api/config/saved"):
            self.assertEqual(c.get(path, headers={"host": "127.0.0.1"}).status_code, 401)

    # ------------------------------------------------------------------ saved

    def test_a_config_saved_by_name_comes_back_as_a_form(self):
        c = self._client()
        form = c.post("/api/config/form", headers=self.H,
                      json={"tool": "bindcraft2", "param": "config", "brief": BRIEF,
                            "settings": {"max_trajectories": "250"}}).json()
        built = c.post("/api/config/build", headers=self.H,
                       json={"tool": "bindcraft2", "param": "config", "values": form["values"],
                             "name": "bulk30", "save": "true"}).json()
        self.assertTrue(built["ok"], built)
        self.assertEqual([e["label"] for e in built["saved_list"]], ["bulk30"])
        back = c.get("/api/config/saved?name=bulk30.json", headers=self.H).json()
        self.assertEqual(back["tool"], "bindcraft2")
        self.assertEqual(back["values"]["max_trajectories"], "250")

    def test_an_unknown_saved_config_is_a_404_shaped_refusal(self):
        r = self._client().get("/api/config/saved?name=nope.json", headers=self.H)
        self.assertEqual(r.json()["code"], "not_found")

    def test_saved_configs_are_not_called_presets(self):
        """`plain/presets.py` already exists here and means a whole pipeline. Two things called
        presets in one console is how a person ends up loading the wrong one."""
        c = self._client().get("/api/config/catalogue", headers=self.H).json()
        self.assertIn("saved", c)
        self.assertNotIn("presets", c)

    # ------------------------------------------------------------------ the kit's own directories

    def test_the_suite_does_not_write_into_the_kits_uploads(self):
        before = sorted(p.name for p in (ROOT / "uploads").glob("*")) \
            if (ROOT / "uploads").is_dir() else []
        c = self._client()
        c.post("/api/config/build", headers=self.H,
               json={"tool": "rfd3", "param": "spec",
                     "values": {"contig": "A1-10,/0,20-30"}, "name": "x", "save": "true"})
        after = sorted(p.name for p in (ROOT / "uploads").glob("*")) \
            if (ROOT / "uploads").is_dir() else []
        self.assertEqual(before, after)


class WhatThePageIsPromised(unittest.TestCase):
    """Facts the page's javascript keys off, asserted here so a rename fails a test rather than
    quietly drawing an empty box."""

    def test_the_schema_marks_a_buildable_file_parameter(self):
        from plain import schema
        cat = schema.catalogue()
        self.assertTrue(cat["bindcraft"]["params"]["settings"]["builds"])
        self.assertTrue(cat["mpnn"]["params"]["bias_aa_jsonl"]["builds"])
        self.assertNotIn("builds", cat["mpnn"]["params"]["pdb"],
                         "a target structure is data, not configuration")

    def test_every_buildable_parameter_is_a_file_the_picker_can_also_fill(self):
        # The third button sits in the same row as `Choose file...` and `Fetch`, so a parameter
        # that has a form but no upload would draw a button with nowhere to put its answer.
        from plain import schema
        for tool, param in list(configs.CONFIGS) + list(configs.DERIVED):
            sp = schema.SCHEMA[tool][param]
            self.assertTrue(sp.get("upload"), "%s.%s has a form and does not upload"
                            % (tool, param))


if __name__ == "__main__":
    unittest.main()

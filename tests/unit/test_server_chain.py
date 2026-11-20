"""Tests for the brief, chain and preset routes (layers B, C and D) through the real app.

FakeTransport and FakeWriter, so no ssh and no sbatch. What is being proved is that these three
layers add no new way to reach the cluster: a brief becomes parameters, a chain becomes one ordinary
plan per stage, and both still have to be shown before anything can be sent.
"""
import json
import sys
import tempfile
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

from plain import submit as submitting                                 # noqa: E402
from plain.transport import FakeTransport, ReadOnlyTransport           # noqa: E402

PROF = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
TOKEN = "t" * 20
FACTS = ("SPACE|104857600|/hpc/group\n"
         "NODE|gpu:a6000:4(S:0-1)|gpu:a6000:0(IDX:N/A)|idle\n"
         "P|/hpc/x/t.pdb|file|4096\n")
BRIEF = {"target": "/hpc/x/t.pdb", "target_chain": "A", "target_range": "310-503",
         "hotspots": "A384,A408", "binder_len": "60-100", "num_designs": 2}


@unittest.skipIf(TestClient is None, "fastapi not installed")
class Base(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.t = FakeTransport({"p_info": FACTS, "chk()": "OK|/lab/ProteinMPNN\n"})
        self.w = submitting.FakeWriter(job_ids=["111", "222", "333"])
        self.app = server.create_app(PROF, ReadOnlyTransport(self.t), TOKEN, writer=self.w,
                                     audit_log=str(tmp / "audit.log"), uploads_dir=tmp / "uploads")
        self.c = TestClient(self.app, base_url="http://127.0.0.1:8765")
        self.h = {"X-Plain-Token": TOKEN}

    def post(self, path, body):
        return self.c.post(path, headers=self.h, json=body)


class BriefRouteTests(Base):
    def test_the_fields_and_the_refusals_are_both_served(self):
        j = self.c.get("/api/brief", headers=self.h).json()
        self.assertIn("target", j["fields"])
        self.assertTrue(j["fields"]["target"].get("required"))
        self.assertIn("rfd3", j["tools"])
        self.assertIn("mosaic", j["unsupported"], "a tool a brief cannot drive says why")
        self.assertTrue(j["staging"])

    def test_one_brief_is_spelled_four_ways(self):
        got = {}
        for tool in ("rfd1", "rfd3", "rfd4"):
            j = self.post("/api/brief/apply", {"tool": tool, "brief": BRIEF}).json()
            self.assertTrue(j["ok"], j["problems"])
            got[tool] = j["params"]
            self.assertTrue(j["notes"], "%s must explain its own spelling" % tool)
        self.assertEqual(got["rfd1"]["hotspots"], "[A384,A408]")
        self.assertEqual(got["rfd4"]["hotspots"], "A384,A408", "rfd4 takes no brackets")
        self.assertEqual(got["rfd4"]["residues"], "310-503")
        spec = json.loads(Path(got["rfd3"]["spec"]).read_text())
        self.assertIn("310-503", json.dumps(spec))
        self.assertNotIn("hotspots", got["rfd3"], "rfd3 carries them inside its spec, not as a param")

    def test_a_bad_brief_gives_no_parameters_at_all(self):
        j = self.post("/api/brief/apply", {"tool": "rfd1", "brief": dict(BRIEF, hotspots="nope")}).json()
        self.assertFalse(j["ok"])
        self.assertEqual(j["params"], {})
        self.assertEqual([p["param"] for p in j["problems"]], ["hotspots"])

    def test_bindcraft_refuses_a_local_target_before_the_gpu_is_booked(self):
        local = str(ROOT / "tests" / "snapshots" / "profile_frozen.json")
        j = self.post("/api/brief/apply", {"tool": "bindcraft", "brief": dict(BRIEF, target=local)}).json()
        self.assertFalse(j["ok"])
        self.assertIn("inside its settings file", j["problems"][0]["message"])


class LinkRouteTests(Base):
    def test_the_links_and_the_reasons_a_pair_is_not_offered(self):
        j = self.c.get("/api/chain/links", headers=self.h).json()
        self.assertIn("mpnn", j["followers"]["rfd3"])
        self.assertIn("esmfold2", j["followers"]["mpnn"])
        pairs = {(w["from"], w["to"]) for w in j["why_not"]}
        self.assertIn(("bindcraft", "mpnn"), pairs)
        for link in j["links"]:
            self.assertTrue(link["note"], "%s -> %s does not say what it converts"
                            % (link["from"], link["to"]))


class ChainRouteTests(Base):
    STAGES = [{"tool": "rfd3", "params": {"spec": "/hpc/x/t.pdb", "num_designs": "2"}},
              {"tool": "mpnn", "params": {}},
              {"tool": "alphafast", "params": {}}]

    def planned(self, stages=None):
        return self.post("/api/chain/plan", {"stages": stages or self.STAGES}).json()

    def test_a_chain_is_planned_stage_by_stage_with_a_token_each(self):
        j = self.planned()
        self.assertTrue(j["ok"], [c for s in j["stages"] for c in s["checks"] if c["status"] == "fail"])
        self.assertEqual([s["tool"] for s in j["stages"]], ["rfd3", "mpnn", "alphafast"])
        self.assertEqual(len({s["plan_token"] for s in j["stages"]}), 3)
        self.assertTrue(j["needs_push"], "the conversion runs a script out of the repo")
        self.assertTrue(j["can_submit"])
        self.assertEqual(self.w.calls, [], "planning writes nothing")

    def test_a_chained_input_is_pending_and_not_missing(self):
        j = self.planned()
        pend = [c for c in j["stages"][1]["checks"] if "does not exist yet" in (c.get("message") or "")]
        self.assertTrue(pend, "a path stage 1 creates must not be reported as missing")
        self.assertTrue(all(c["status"] != "fail" for c in j["stages"][1]["checks"]))

    def test_an_impossible_pair_is_refused_with_the_reason(self):
        j = self.planned([{"tool": "bindcraft", "params": {}}, {"tool": "mpnn", "params": {}}])
        self.assertFalse(j["ok"])
        self.assertEqual(j["stages"], [])
        msg = " ".join(p["message"] for p in j["problems"])
        self.assertIn("design_path", msg, "it says why, not just no")

    def test_sending_a_chain_queues_it_in_order_with_dependencies(self):
        j = self.planned()
        r = self.post("/api/chain", {"plan_tokens": [s["plan_token"] for s in j["stages"]]}).json()
        self.assertTrue(r["submitted"])
        self.assertEqual([q["job_id"] for q in r["queued"]], ["111", "222", "333"])
        deps = [c[3] for c in self.w.calls if c[0] == "send"]
        self.assertEqual(deps, [None, "111", "222"])

    def test_a_chain_cannot_be_sent_without_being_planned(self):
        r = self.post("/api/chain", {"plan_tokens": ["f" * 64]})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["code"], "no_such_plan")
        self.assertEqual(self.w.calls, [])

    def test_a_read_only_console_refuses_the_chain_route(self):
        app = server.create_app(PROF, ReadOnlyTransport(self.t), TOKEN)
        c = TestClient(app, base_url="http://127.0.0.1:8765")
        r = c.post("/api/chain", headers=self.h, json={"plan_tokens": ["a" * 64]})
        self.assertEqual((r.status_code, r.json()["code"]), (403, "read_only"))


class PresetRouteTests(Base):
    def test_the_catalogue_lists_the_filters_and_the_gaps(self):
        j = self.c.get("/api/presets", headers=self.h).json()["presets"]
        by = {p["name"]: p for p in j}
        self.assertEqual(by["plain_funnel"]["tools"],
                         ["rfd3", "filter_backbones", "mpnn", "filter_seqs", "esmfold2",
                          "filter_structures", "af3"])
        self.assertTrue(by["opt_v2"]["missing"])
        self.assertEqual(by["bdark_validate"]["tools"][-1], "combine_targets")
        self.assertTrue(by["bdark_validate"]["needs"],
                        "the dual-target preset names the fields only the person can fill")

    def test_a_preset_expands_into_stages_that_plan_cleanly(self):
        e = self.post("/api/presets/expand", {"preset": "plain_funnel", "brief": BRIEF}).json()
        self.assertTrue(e["ok"], e["problems"])
        j = self.post("/api/chain/plan", {"stages": e["stages"]}).json()
        fails = [(s["tool"], c["id"], c.get("message")) for s in j["stages"] for c in s["checks"]
                 if c["status"] == "fail"]
        self.assertEqual(fails, [])
        self.assertTrue(j["ok"])

    def test_a_preset_with_a_filter_still_plans_one_script_per_step(self):
        """The filters are their own jobs, which is what lets a threshold be changed and re-run
        without re-running generation. If a filter ever stopped being a stage of its own, this plan
        would get shorter and nothing else would say so."""
        e = self.post("/api/presets/expand", {"preset": "opt_v2", "brief": BRIEF}).json()
        j = self.post("/api/chain/plan", {"stages": e["stages"]}).json()
        self.assertEqual([s["tool"] for s in j["stages"]],
                         ["rfd3", "filter_backbones", "mpnn", "filter_seqs", "alphafast",
                          "filter_structures"])
        for s in j["stages"]:
            self.assertTrue(s["script"].strip(), "%s planned no script" % s["tool"])

    def test_an_unknown_preset_is_refused_by_the_route(self):
        e = self.post("/api/presets/expand", {"preset": "nope", "brief": BRIEF}).json()
        self.assertFalse(e["ok"])
        self.assertEqual(e["stages"], [])
        self.assertEqual(e["problems"][0]["code"], "unknown_preset")


if __name__ == "__main__":
    unittest.main()

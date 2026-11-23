"""Tests for the brief, chain, preset and pipeline routes (layers B to E) through the real app.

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

    def test_bindcraft_takes_a_local_target_and_says_how_it_reaches_the_cluster(self):
        """This route used to REFUSE a local target, and that refusal was the whole reason bc1 and
        bc2 were the two generators with no accession fetch beside a target: the fetch downloads to
        this machine, and a local path written inside bindcraft's settings JSON named nothing the
        cluster has. The adapter repoints `starting_pdb` at the uploaded copy now, so the target is
        an ordinary file parameter, and the note is what says so before a GPU is booked."""
        local = str(ROOT / "tests" / "snapshots" / "profile_frozen.json")
        j = self.post("/api/brief/apply", {"tool": "bindcraft", "brief": dict(BRIEF, target=local)}).json()
        self.assertTrue(j["ok"], j["problems"])
        self.assertEqual(j["params"]["pdb"], local)
        why = [n["why"] for n in j["notes"] if n["param"] == "pdb"]
        self.assertTrue(why, "a path that moves between machines has to say where it lands")
        self.assertIn("starting_pdb", why[0])

    def test_the_target_is_offered_to_the_viewer_and_the_fetch_on_every_generator(self):
        """One assertion for the thing that was missing, derived rather than listed: the accession
        box and the structure picker are both offered on a parameter with `role="structure"`, so a
        generator without one cannot be given a target by either, whatever the form looks like."""
        j = self.c.get("/api/schema", headers=self.h).json()
        for tool in ("rfd1", "rfd3", "rfd4", "bindcraft", "bindcraft2"):
            ps = j["tools"][tool]["params"]
            structural = [k for k, v in ps.items() if v.get("role") == "structure"]
            self.assertEqual(len(structural), 1,
                             "%s has %r with role=structure; the page takes the first, so exactly "
                             "one is the contract" % (tool, structural))
            self.assertTrue(ps[structural[0]]["upload"],
                            "%s: a fetched or picked file is local, so the field has to upload"
                            % tool)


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


FUNNEL = [{"tool": "rfd3", "params": {}},
          {"tool": "filter_backbones", "params": {}},
          {"tool": "mpnn", "params": {}},
          {"tool": "filter_seqs", "params": {}},
          {"tool": "esmfold2", "params": {}},
          {"tool": "filter_structures", "params": {"min_plddt": "70"}},
          {"tool": "af3", "params": {}}]


class PipelineRouteTests(Base):
    def test_the_catalogue_offers_the_roles_the_filters_and_the_health(self):
        j = self.c.get("/api/pipeline/catalogue", headers=self.h).json()
        self.assertEqual([r["role"] for r in j["roles"]], ["backbone", "sequence", "structure"])
        self.assertTrue(j["filters"])
        self.assertIn("combine_targets", j["multi_input"])
        statuses = {t["status"] for r in j["roles"] for t in r["tools"]}
        self.assertTrue(statuses, "a tool with no health is 'unchecked', never a silent pass")

    def test_the_flow_route_answers_the_whole_editor_in_one_call(self):
        j = self.post("/api/pipeline/flow", {"brief": BRIEF, "steps": FUNNEL}).json()
        self.assertTrue(j["ok"], j["problems"])
        self.assertEqual(len(j["nodes"]), 7)
        self.assertEqual(len(j["edges"]), 6)
        self.assertEqual(len(j["alternatives"]), 7, "one answer per node")
        self.assertEqual(len(j["inserts"]), 8, "one answer per gap, including both ends")
        self.assertEqual([n["index"] for n in j["nodes"] if n["drops"]], [1, 3, 5])

    def test_the_flow_route_reaches_nothing(self):
        """It is called on every edit, so it must not cost an ssh round trip. FakeTransport counts
        them, which is the only way to assert "pure" from outside."""
        before = len(self.t.calls)
        self.post("/api/pipeline/flow", {"brief": BRIEF, "steps": FUNNEL})
        self.assertEqual(len(self.t.calls), before)

    def test_a_broken_pipeline_comes_back_drawable_with_its_problem_named(self):
        j = self.post("/api/pipeline/flow",
                      {"brief": BRIEF, "steps": [{"tool": "rfd3"}, {"tool": "filter_structures"}]}).json()
        self.assertFalse(j["ok"])
        self.assertEqual(len(j["nodes"]), 2, "the editor has to show the graph while it is wrong")
        self.assertTrue(j["problems"][0]["message"])

    def test_build_hands_back_stages_that_plan_cleanly(self):
        b = self.post("/api/pipeline/build", {"brief": BRIEF, "steps": FUNNEL}).json()
        self.assertTrue(b["ok"], b["problems"])
        j = self.post("/api/chain/plan", {"stages": b["stages"]}).json()
        fails = [(s["tool"], c["id"], c.get("message")) for s in j["stages"] for c in s["checks"]
                 if c["status"] == "fail"]
        self.assertEqual(fails, [])
        self.assertTrue(j["ok"])
        self.assertEqual(len(j["stages"]), 7, "a filter is its own job, so it is its own script")

    def test_a_dual_target_pipeline_survives_the_round_trip_through_json(self):
        """The regression this route was patched for: a step with TWO parents. An `after` coerced to
        one int makes the AND-gate read a single target and answer the first question twice."""
        steps = [{"tool": "filter_seqs", "params": {"in_dir": "/hpc/x/seqs"}, "root": True},
                 {"tool": "af3", "params": {"target_pdb": "/hpc/x/t.pdb"}, "label": "primary"},
                 {"tool": "af3", "params": {"target_pdb": "/hpc/x/lov2.pdb"}, "after": 0,
                  "label": "secondary"},
                 {"tool": "combine_targets", "params": {"min_weakest": "0.70"}, "after": [1, 2]}]
        f = self.post("/api/pipeline/flow", {"brief": {}, "steps": steps}).json()
        self.assertTrue(f["ok"], f["problems"])
        self.assertEqual(sorted((e["from"], e["to"]) for e in f["edges"]),
                         [(0, 1), (0, 2), (1, 3), (2, 3)])
        b = self.post("/api/pipeline/build", {"brief": {}, "steps": steps}).json()
        self.assertEqual(b["stages"][3]["after"], [1, 2])
        j = self.post("/api/chain/plan", {"stages": b["stages"]}).json()
        self.assertIn("=", j["stages"][3]["params"]["dirs"],
                      "one labelled directory per target, which is what the AND-gate compares")

    def test_a_per_stage_slurm_override_survives_as_far_as_the_submit(self):
        """Found on the first real submit. The plan rendered with --gres=gpu:5000_ada:1, the store
        kept `overrides` from `p.get("overrides")`, `plan_chain` never put it there, and `submit()`
        re-rendered the default a6000 script and refused the token as "plan_changed". The guard was
        right and the plan was lying: it has to return what it was planned with.

        Worth a test rather than a fix alone, because the failure is invisible until somebody sends
        a chain with an override, and the message it gives blames the wrong thing."""
        # The override is a GPU TYPE, which is the case that found this, and it means the partition
        # has to actually have one: the `gpu_idle` check knows the difference between "none free"
        # and "no such card here", and it is right to fail the second.
        self.t.responses["p_info"] = FACTS + "NODE|gpu:5000_ada:4(S:1)|gpu:5000_ada:0(IDX:N/A)|idle\n"
        stages = [{"tool": "rfd1", "params": {"pdb": "/hpc/x/t.pdb", "num_designs": "1",
                                              "contigs": "[A1-187/0 60-90]"},
                   "slurm": {"gres": "gpu:5000_ada:1"}},
                  {"tool": "mpnn", "params": {"num_seqs": "2"}}]
        j = self.post("/api/chain/plan", {"stages": stages}).json()
        self.assertTrue(j["ok"], j.get("problems"))
        self.assertIn("gpu:5000_ada:1", j["stages"][0]["script"])
        self.assertEqual(j["stages"][0]["overrides"], {"gres": "gpu:5000_ada:1"},
                         "the plan must say what it was rendered with")
        r = self.post("/api/chain", {"plan_tokens": [p["plan_token"] for p in j["stages"]],
                                     "confirm": "true"}).json()
        self.assertTrue(r.get("ok"), r)
        sent = [c for c in self.w.calls if c[0] == "send"]
        self.assertEqual(len(sent), 2)
        self.assertIn("gpu:5000_ada:1", sent[0][2], "the script that was sent is the one reviewed")

    def test_the_pipeline_routes_still_cannot_submit_anything(self):
        """Layer E adds no new way to reach the cluster: the only door is /api/chain, and it only
        accepts tokens for plans that were shown first."""
        b = self.post("/api/pipeline/build", {"brief": BRIEF, "steps": FUNNEL}).json()
        r = self.post("/api/chain", {"plan_tokens": ["nope"], "confirm": "true"})
        self.assertGreaterEqual(r.status_code, 400)
        self.assertEqual([c for c in self.w.calls if c[0] == "send"], [], "nothing was sent")
        self.assertTrue(b["ok"], "and the build itself still worked")


if __name__ == "__main__":
    unittest.main()

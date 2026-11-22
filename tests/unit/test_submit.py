"""Tests for plain/submit.py, the only code in this kit that writes on the cluster.

Every test here uses FakeWriter, so nothing can reach ssh, scp or sbatch. What is being proved is the
refusals: a submit must be impossible except for a plan that was shown, unchanged, confirmed, and not
already sent.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import core, plan, submit                                     # noqa: E402
from plain.transport import FakeTransport, ReadOnlyTransport             # noqa: E402

PROF = json.loads((ROOT / "tests" / "snapshots" / "profile_frozen.json").read_text())
HEALTHY = {"tools": {"mpnn": {"status": "ok", "problems": []}, "rfd1": {"status": "ok", "problems": []}}}
NODES = "NODE|gpu:a6000:4(S:0-1)|gpu:a6000:0(IDX:N/A)|idle\n"
SPACE = "SPACE|104857600|/hpc/group\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.t = FakeTransport({"p_info": SPACE + NODES + "P|/hpc/x/t.pdb|file|4096\n"})
        self.store = submit.PlanStore()
        self.w = submit.FakeWriter()
        self.log = Path(tempfile.mkdtemp()) / "audit.log"

    def make_plan(self, tool="mpnn", params=None, **kw):
        params = params if params is not None else {"pdb": "/hpc/x/t.pdb", "chains": "A"}
        p = plan.plan(tool, params, PROF, ReadOnlyTransport(self.t), health=HEALTHY, **kw)
        self.store.remember(p, params, kw.get("overrides") or {})
        return p

    def send(self, token, **kw):
        kw.setdefault("log", str(self.log))
        return submit.submit(token, self.store, PROF, self.w, **kw)


class SubmitTests(Base):
    def test_a_reviewed_plan_is_sent_exactly_as_reviewed(self):
        p = self.make_plan()
        r = self.send(p["plan_token"])
        self.assertEqual((r["submitted"], r["job_id"]), (True, "123456"))
        kinds = [c[0] for c in self.w.calls]
        # put_text is plain.json, the record a re-run is rebuilt from, written before sbatch
        self.assertEqual(kinds, ["mkdir", "put_text", "send"])   # no local input, so nothing to upload
        self.assertEqual(self.w.calls[0][1], p["run_dir"] + "/inputs")
        self.assertEqual(self.w.calls[-1][2], p["script"], "the bytes sent must be the bytes shown")

    def test_an_unknown_token_cannot_submit_anything(self):
        self.make_plan()
        with self.assertRaises(submit.SubmitError) as cm:
            self.send("f" * 64)
        self.assertEqual(cm.exception.code, "no_such_plan")
        self.assertEqual(self.w.calls, [])

    def test_the_same_token_twice_returns_the_first_job_instead_of_a_second_one(self):
        """A double click, or a retried request, must not queue the job twice."""
        p = self.make_plan()
        first = self.send(p["plan_token"])
        again = self.send(p["plan_token"])
        self.assertEqual((again["submitted"], again["already"]), (False, True))
        self.assertEqual(again["job_id"], first["job_id"])
        self.assertEqual([c[0] for c in self.w.calls], ["mkdir", "put_text", "send"],
                         "nothing ran the second time")

    def test_a_plan_whose_script_no_longer_renders_the_same_is_refused(self):
        """Defence in depth against a change between plan and submit: an edited adapter, a profile
        key, anything. The token is the hash of the script, so it cannot stay valid."""
        p = self.make_plan()
        self.store.get(p["plan_token"])["params"]["num_seqs"] = "99"
        with self.assertRaises(submit.SubmitError) as cm:
            self.send(p["plan_token"])
        self.assertEqual(cm.exception.code, "plan_changed")
        self.assertEqual(self.w.calls, [])

    def test_a_plan_with_a_failing_check_cannot_be_submitted_at_all(self):
        self.t.responses = {"p_info": SPACE + NODES + "P|/hpc/x/t.pdb|missing|0\n"}
        p = self.make_plan()
        self.assertFalse(p["ok"])
        with self.assertRaises(submit.SubmitError) as cm:
            self.send(p["plan_token"])
        self.assertEqual(cm.exception.code, "plan_failed_checks")
        self.assertEqual(self.w.calls, [])

    def test_a_plan_that_needs_confirmation_is_refused_without_one(self):
        self.t.responses = {"p_info": "SPACE|10485760|/hpc/group\n" + NODES + "P|/hpc/x/t.pdb|file|10\n"}
        p = self.make_plan()                       # low space: warn, confirm required
        self.assertTrue(p["confirm_required"])
        with self.assertRaises(submit.SubmitError) as cm:
            self.send(p["plan_token"])
        self.assertEqual(cm.exception.code, "confirmation_required")
        self.assertEqual(self.w.calls, [])
        self.assertTrue(self.send(p["plan_token"], confirm=True)["submitted"])

    def test_a_local_input_is_uploaded_before_the_job_is_sent(self):
        local = str(ROOT / "tests" / "tiny.pdb")
        p = self.make_plan(params={"pdb": local, "chains": "A"})
        self.send(p["plan_token"])
        self.assertEqual([c[0] for c in self.w.calls], ["mkdir", "upload", "put_text", "send"])
        self.assertEqual(self.w.calls[1][1], local)
        self.assertTrue(self.w.calls[1][2].endswith("/inputs/tiny.pdb"))

    def test_a_failed_upload_stops_before_sbatch(self):
        self.w = submit.FakeWriter(fail="upload")
        p = self.make_plan(params={"pdb": str(ROOT / "tests" / "tiny.pdb"), "chains": "A"})
        with self.assertRaises(submit.SubmitError):
            self.send(p["plan_token"])
        self.assertNotIn("send", [c[0] for c in self.w.calls])
        self.assertIsNone(self.store.get(p["plan_token"])["job_id"], "a failure must not look submitted")

    def test_a_refused_sbatch_leaves_the_plan_submittable_again(self):
        self.w = submit.FakeWriter(fail="send")
        p = self.make_plan()
        with self.assertRaises(submit.SubmitError) as cm:
            self.send(p["plan_token"])
        self.assertEqual(cm.exception.code, "sbatch_failed")
        self.assertIsNone(self.store.get(p["plan_token"])["job_id"])


class AuditTests(Base):
    def test_every_submit_leaves_two_lines_before_and_after(self):
        p = self.make_plan()
        self.send(p["plan_token"])
        lines = [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([x["event"] for x in lines], ["submitting", "submitted"])
        self.assertEqual(lines[1]["job_id"], "123456")
        self.assertEqual(lines[0]["run_id"], p["run_id"])
        self.assertEqual(len(lines[0]["token"]), 16, "the log keeps a prefix, not the whole token")

    def test_an_attempt_that_failed_still_left_its_first_line(self):
        """So a submit that died between sbatch and the reply is still visible as having happened."""
        self.w = submit.FakeWriter(fail="send")
        p = self.make_plan()
        with self.assertRaises(submit.SubmitError):
            self.send(p["plan_token"])
        lines = [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([x["event"] for x in lines], ["submitting"])

    def test_an_unwritable_log_does_not_stop_an_approved_job(self):
        p = self.make_plan()
        r = self.send(p["plan_token"], log=str(ROOT / "no" / "such" / "dir" / "audit.log"))
        self.assertTrue(r["submitted"])


class StoreTests(Base):
    def test_the_store_is_bounded_and_drops_the_oldest(self):
        s = submit.PlanStore(limit=2)
        for i in range(3):
            s.remember({"plan_token": "t%d" % i, "tool": "mpnn", "run_id": "r", "run_dir": "/d",
                        "script": "s", "uploads": [], "confirm_required": False, "ok": True,
                        "checks": []}, {}, {})
        self.assertIsNone(s.get("t0"))
        self.assertIsNotNone(s.get("t2"))

    def test_the_store_keeps_the_params_that_were_reviewed_not_the_ones_sent_later(self):
        p = self.make_plan()
        rec = self.store.get(p["plan_token"])
        self.assertEqual(rec["params"], {"pdb": "/hpc/x/t.pdb", "chains": "A"})
        self.assertEqual(rec["run_id"], p["run_id"])


class CancelTests(Base):
    """scancel, step 7. The thing being proved is that it acts only on this user's own live jobs."""

    def queue(self, text):
        return ReadOnlyTransport(FakeTransport({"squeue": text}))

    def test_a_live_job_of_mine_is_cancelled(self):
        t = self.queue("62110609|RUNNING|plain_mpnn|common\n")
        r = submit.cancel("62110609", PROF, t, self.w, log=str(self.log))
        self.assertEqual((r["ok"], r["was"]), (True, "RUNNING"))
        self.assertEqual(self.w.calls, [("cancel", "62110609")])

    def test_a_job_squeue_does_not_return_is_not_cancelled(self):
        """`-j` and `-u` together: squeue asked for an id alone would describe somebody else's job,
        and an empty answer also covers a job that already finished. Both mean: not yours to cancel."""
        t = self.queue("")
        with self.assertRaises(submit.SubmitError) as cm:
            submit.cancel("62110609", PROF, t, self.w, log=str(self.log))
        self.assertEqual(cm.exception.code, "not_cancellable")
        self.assertEqual(self.w.calls, [])

    def test_a_job_id_that_is_not_a_number_never_reaches_squeue(self):
        inner = FakeTransport({"squeue": "x"})
        for bad in ("; scancel -u spa29", "all", "-u spa29", ""):
            with self.assertRaises(submit.SubmitError, msg=bad) as cm:
                submit.cancel(bad, PROF, ReadOnlyTransport(inner), self.w, log=str(self.log))
            self.assertEqual(cm.exception.code, "bad_job_id")
        self.assertEqual(inner.calls, [])
        self.assertEqual(self.w.calls, [])

    def test_a_row_for_a_different_id_is_not_taken_as_a_match(self):
        t = self.queue("62110610|RUNNING|plain_mpnn|common\n")
        with self.assertRaises(submit.SubmitError):
            submit.cancel("62110609", PROF, t, self.w, log=str(self.log))
        self.assertEqual(self.w.calls, [])

    def test_a_cancel_is_audited(self):
        t = self.queue("62110609|PENDING|plain_mpnn|common\n")
        submit.cancel("62110609", PROF, t, self.w, log=str(self.log), run_id="20261118_120000_mpnn_x")
        line = json.loads(self.log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((line["event"], line["job_id"], line["state_was"]),
                         ("cancelled", "62110609", "PENDING"))

    def test_the_audited_run_id_is_the_run_id_and_not_the_job_name(self):
        """A job's name is `plain_<tool>`. The first version wrote that under `run_id`, in a durable
        record, which is the kind of mislabel nobody notices until the log is the only evidence."""
        t = self.queue("62110609|PENDING|plain_mpnn|common\n")
        submit.cancel("62110609", PROF, t, self.w, log=str(self.log), run_id="20261118_120000_mpnn_x")
        line = json.loads(self.log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(line["run_id"], "20261118_120000_mpnn_x")
        self.assertEqual(line["job_name"], "plain_mpnn")


class RerunTests(Base):
    """A re-run is rebuilt from the plain.json that submit wrote, never from the rendered script."""

    def test_the_spec_a_submit_left_is_what_comes_back(self):
        p = self.make_plan()
        self.send(p["plan_token"])
        written = [c for c in self.w.calls if c[0] == "put_text"][0]
        self.assertTrue(written[1].endswith("/plain.json"))
        t = ReadOnlyTransport(FakeTransport({"plain.json": written[2]}))
        spec = submit.rerun_spec(PROF, t, p["run_id"])
        self.assertEqual((spec["found"], spec["tool"]), (True, "mpnn"))
        self.assertEqual(spec["params"], {"pdb": "/hpc/x/t.pdb", "chains": "A"})

    def test_an_uploaded_input_points_at_the_old_runs_copy(self):
        """Re-running must not depend on the local file still being on this machine."""
        local = str(ROOT / "tests" / "tiny.pdb")
        p = self.make_plan(params={"pdb": local, "chains": "A"})
        self.send(p["plan_token"])
        written = [c for c in self.w.calls if c[0] == "put_text"][0]
        t = ReadOnlyTransport(FakeTransport({"plain.json": written[2]}))
        spec = submit.rerun_spec(PROF, t, p["run_id"])
        self.assertTrue(spec["params"]["pdb"].endswith("/inputs/tiny.pdb"))
        self.assertTrue(spec["params"]["pdb"].startswith("/"))

    def test_a_run_without_a_spec_says_so_instead_of_guessing(self):
        t = ReadOnlyTransport(FakeTransport({"plain.json": "NO_SPEC\n"}))
        spec = submit.rerun_spec(PROF, t, "20261118_214153_mpnn_uitest")
        self.assertFalse(spec["found"])
        self.assertIn("not recorded", spec["message"])

    def test_unreadable_json_is_not_half_parsed(self):
        t = ReadOnlyTransport(FakeTransport({"plain.json": "{broken"}))
        self.assertFalse(submit.rerun_spec(PROF, t, "20261118_214153_mpnn_uitest")["found"])

    def test_plain_json_is_written_before_sbatch(self):
        """So a failure writing it costs nothing. Afterwards the job would already be queued."""
        self.w = submit.FakeWriter(fail="put_text")
        p = self.make_plan()
        with self.assertRaises(submit.SubmitError):
            self.send(p["plan_token"])
        self.assertNotIn("send", [c[0] for c in self.w.calls])


class WriterTests(unittest.TestCase):
    def test_the_read_only_transport_would_refuse_everything_a_submit_does(self):
        """Why writing needs its own object: these are exactly the verbs the read path forbids."""
        t = ReadOnlyTransport(FakeTransport({}))
        for cmd in ("mkdir -p /x/inputs", "cat > /x/job.sbatch", "sbatch job.sbatch", "scp a b"):
            with self.assertRaises(PermissionError, msg=cmd):
                t.run(cmd)

    def test_ssh_writer_is_the_only_real_one_and_the_fake_records_instead(self):
        w = submit.FakeWriter()
        w.mkdir("/x"); w.upload("a", "/x/a"); out = w.send("/x", "#!/bin/bash\n")
        self.assertEqual([c[0] for c in w.calls], ["mkdir", "upload", "send"])
        self.assertIn("123456", out)
        self.assertTrue(issubclass(submit.SshWriter, submit.Writer))


class RenderAgreementTests(Base):
    def test_submit_renders_the_same_bytes_as_core_render_sbatch(self):
        p = self.make_plan()
        rec = self.store.get(p["plan_token"])
        remote = core.prepare_files(rec["tool"], rec["params"], PROF, rec["run_dir"], upload=False)
        self.assertEqual(core.render_sbatch(rec["tool"], remote, PROF, rec["run_dir"], {}), p["script"])


class WalltimeTests(Base):
    """One `time` in the slurm block served 27 tools, so a four minute rfd3 asked for twelve hours.

    That is not wasted compute, SLURM bills what you use, but it is a worse queue position: the
    scheduler backfills short jobs into gaps a twelve hour reservation cannot fit in. The number
    is now per tool, measured, and still overridable, because the two mistakes are not symmetric:
    a lost slot costs minutes and a walltime that kills a job at 95% costs the run.
    """

    def time_of(self, tool, params=None, overrides=None):
        script = core.render_sbatch(tool, params or {}, PROF, "/R/plain_runs/x", overrides or {})
        for line in script.split("\n"):
            if line.startswith("#SBATCH --time="):
                return line.split("=", 1)[1]
        self.fail("no --time in the rendered script")

    def test_the_tool_decides_not_the_block(self):
        self.assertEqual(PROF["slurm"]["time"], "12:00:00", "the block's catch-all")
        self.assertEqual(self.time_of("mpnn", dict(pdb="/R/t.pdb", chains="A")), "02:00:00")
        self.assertEqual(self.time_of("bindcraft", dict(settings="/R/s.json", advanced="/R/a.json")), "16:00:00",
                         "a campaign is meant to run for hours; it is not an outlier to clip")

    def test_every_wired_tool_that_renders_a_script_has_a_measured_number(self):
        """A tool with no walltime silently falls back to the block, which is how this started.
        optimize_mpnn is the one exception on purpose: it is a driver, it renders no sbatch."""
        from plain.registry import REGISTRY, WALLTIME
        missing = sorted(t for t, v in REGISTRY.items()
                         if v.get("wired") and t != "optimize_mpnn" and t not in WALLTIME)
        self.assertEqual(missing, [])

    def test_a_site_override_in_the_profile_beats_the_table(self):
        prof = json.loads(json.dumps(PROF))
        prof["tools"]["mpnn"]["time"] = "00:20:00"
        script = core.render_sbatch("mpnn", dict(pdb="/R/t.pdb", chains="A"), prof,
                                    "/R/plain_runs/x", {})
        self.assertIn("#SBATCH --time=00:20:00", script)

    def test_the_command_line_beats_everything(self):
        self.assertEqual(self.time_of("mpnn", dict(pdb="/R/t.pdb", chains="A"),
                                      {"time": "00:05:00"}), "00:05:00")

    def test_cpus_is_a_flag_like_the_other_three(self):
        """`run` could override partition, gres, mem and time but not the cpu count, so a tool
        that wanted 16 threads needed an edit to the shared profile. --cpus is not --cpu: that
        one moves the whole job to the cpu_slurm block and drops the GPU."""
        import launch
        self.assertEqual(launch.SLURM_FLAGS["cpus"], "cpus_per_task")
        a = launch.build_parser().parse_args(
            ["run", "mpnn", "-p", "pdb=/R/t.pdb", "-p", "chains=A", "--cpus", "16"])
        self.assertEqual(launch._slurm(a), {"cpus_per_task": "16"})
        script = core.render_sbatch("mpnn", dict(pdb="/R/t.pdb", chains="A"), PROF,
                                   "/R/plain_runs/x", launch._slurm(a))
        self.assertIn("#SBATCH --cpus-per-task=16", script)


if __name__ == "__main__":
    unittest.main()

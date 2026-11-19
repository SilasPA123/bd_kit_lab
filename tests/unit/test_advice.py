"""Tests for plain/advice.py: the sentence a lab member reads when a tool will not run.

Nothing here touches a cluster; advice is a pure function. What is being pinned is mostly what it must
NOT say: it must not invent an install command, must not tell someone to chmod a directory that is not
theirs, and must not offer an alternative that is itself broken.

    python -m unittest discover -s tests/unit -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import advice                                                # noqa: E402
from plain.registry import ACCESS, REGISTRY                             # noqa: E402

OK = {"mpnn", "af3", "esmfold2", "rfd1"}


def blocked(key="venv_path", path="/hpc/home/xyz12/.local/v", status="NOACCESS"):
    return [{"key": key, "path": path, "status": status}]


class CauseTests(unittest.TestCase):
    def test_a_working_tool_has_nothing_to_say(self):
        self.assertIsNone(advice.for_tool("mpnn", "ok", [], {}, "me", OK))

    def test_the_cause_names_what_the_path_is_not_the_path(self):
        a = advice.for_tool("boltz", "blocked", blocked(), {}, "me", OK)
        self.assertIn("virtual environment", a["cause"])
        self.assertNotIn("/hpc/home", a["cause"], "the path belongs in its own field, not in the sentence")
        self.assertEqual(a["path"], "/hpc/home/xyz12/.local/v")

    def test_the_worst_problem_decides_the_cause(self):
        """A tool with one missing path and one unreadable path is not a missing tool: the permission
        is the thing the user has to act on, and it is the one that will still be there afterwards."""
        probs = [{"key": "weights_dir", "path": "/w", "status": "MISSING"},
                 {"key": "venv_path", "path": "/v", "status": "NOACCESS"}]
        self.assertIn("closed to your account", advice.for_tool("boltz", "blocked", probs, {}, "me", OK)["cause"])

    def test_an_unknown_profile_key_still_gets_a_sentence(self):
        a = advice.for_tool("boltz", "missing", blocked(key="wobble", path="/x", status="MISSING"), {}, "me", OK)
        self.assertIn("a path it needs", a["cause"])


class ActionTests(unittest.TestCase):
    def test_a_blocked_tool_names_the_owner_and_forbids_fixing_it_yourself(self):
        owners = {"/hpc/home/xyz12/.local/v": {"dir": "/hpc/home/xyz12", "user": "xyz12"}}
        a = advice.for_tool("bindcraft2", "blocked", blocked(), owners, "me", OK)
        self.assertIn("xyz12", a["action"])
        self.assertIn("/hpc/home/xyz12", a["action"])
        self.assertIn("Do not change it yourself", a["action"])
        self.assertEqual(a["ask"], {"user": "xyz12", "dir": "/hpc/home/xyz12"})

    def test_a_directory_that_is_yours_is_yours_to_fix(self):
        owners = {"/hpc/home/xyz12/.local/v": {"dir": "/hpc/group/me", "user": "me"}}
        a = advice.for_tool("bindcraft2", "blocked", blocked(), owners, "me", OK)
        self.assertIn("chmod 711 /hpc/group/me", a["action"])
        self.assertIsNone(a["ask"], "there is nobody to ask: it is the user's own directory")

    def test_a_system_directory_is_not_somebody_to_ask(self):
        """/opt/apps and the OIT module tree are owned by root. "ask root for chmod 711" is advice
        nobody can act on, so it names the lab and Duke OIT instead."""
        owners = {"/opt/apps/x/params": {"dir": "/opt/apps", "user": "root"}}
        a = advice.for_tool("colabfold", "blocked", blocked(key="weights_path", path="/opt/apps/x/params"),
                            owners, "me", OK)
        self.assertNotIn("chmod", a["action"])
        self.assertIn("Duke OIT", a["action"])

    def test_the_one_case_the_user_can_fix_alone_says_so_instead_of_naming_an_owner(self):
        """mmseqs, cd-hit and seqkit are somebody else's non-executable files. `setup-bin` copies them
        into the user's own space, so the right answer is a command, not a request to another person."""
        owners = {"/lab/mmseqs": {"dir": "/lab", "user": "other"}}
        a = advice.for_tool("mmseqs2", "blocked", blocked(key="source_bin", path="/lab/mmseqs",
                                                          status="NOEXEC"), owners, "me", OK)
        self.assertIn("launch.py setup-bin", a["action"])
        self.assertNotIn("chmod", a["action"], "never offer to chmod a file owned by someone else")

    def test_a_missing_tool_with_an_install_job_names_it_as_the_lab_copys_job(self):
        a = advice.for_tool("rfd4", "missing", blocked(status="MISSING"), {}, "me", OK)
        self.assertIn("maintenance/create_rfd4_env.sbatch", a["action"])
        self.assertIn("compute-node job", a["action"], "an install is never a login-node command")
        self.assertEqual(a["install"], "maintenance/create_rfd4_env.sbatch")

    def test_a_missing_tool_without_an_install_job_invents_nothing(self):
        a = advice.for_tool("mpnn", "missing", blocked(key="install_path", path="/x", status="MISSING"),
                            {}, "me", OK)
        self.assertNotIn("maintenance/", a["action"])
        self.assertIn("cluster_profile.json", a["action"])

    def test_no_profile_sends_the_user_back_to_setup(self):
        self.assertIn("setup_profile.py", advice.for_tool("boltz", "no_profile", [], {}, "me", OK)["action"])

    def test_an_unwired_tool_reports_no_cluster_fault_and_keeps_the_reason_as_a_note(self):
        a = advice.for_tool("foldx", "unwired", [], {}, "me", OK)
        self.assertIn("nothing on the cluster is broken", a["action"])
        self.assertIn("licence", a["note"], "the registry's reason is a note, never an instruction")


class AlternativeTests(unittest.TestCase):
    def test_only_tools_that_are_ok_right_now_are_offered(self):
        a = advice.for_tool("boltz", "missing", blocked(status="MISSING"), {}, "me", {"af3", "esmfold2"})
        self.assertTrue(set(a["instead"]) <= {"af3", "esmfold2"})
        self.assertNotIn("alphafast", a["instead"], "alphafast was not ok in this health run")

    def test_a_tool_never_offers_itself(self):
        self.assertNotIn("af3", advice.alternatives("af3", {"af3", "esmfold2"}))

    def test_an_alternative_shares_a_category_or_a_job(self):
        for alt in advice.alternatives("boltz", OK):
            same_cat = REGISTRY[alt]["category"] == REGISTRY["boltz"]["category"]
            shared = set(REGISTRY[alt].get("best_for") or []) & set(REGISTRY["boltz"].get("best_for") or [])
            self.assertTrue(same_cat or shared, alt)


class DriverTests(unittest.TestCase):
    def test_a_driver_points_at_the_tool_that_is_actually_broken(self):
        probs = [{"key": "needs", "path": "mpnn", "status": "missing"}]
        a = advice.for_tool("optimize_mpnn", "missing", probs, {}, "me", OK)
        self.assertIn("mpnn", a["cause"])
        self.assertIn("fix mpnn first", a["action"])
        self.assertIsNone(a["path"], "a driver has no path of its own")

    def test_a_driver_missing_every_alternative_says_any_one_will_do(self):
        probs = [{"key": "needs_any", "path": n, "status": "missing"} for n in ("af3", "esmfold2")]
        a = advice.for_tool("optimize_mpnn", "missing", probs, {}, "me", OK)
        self.assertIn("af3, esmfold2", a["cause"])
        self.assertIn("any one", a["action"])


class TableTests(unittest.TestCase):
    def test_every_access_entry_is_a_real_tool(self):
        self.assertEqual([k for k in ACCESS if k not in REGISTRY], [])

    def test_every_install_job_is_named_as_the_lab_copys_file_and_not_this_kits(self):
        """This kit has no maintenance/ folder, on purpose: an install writes into somebody's space and
        is not something a lab member runs from here. So the text must place the job elsewhere."""
        self.assertFalse((ROOT / "maintenance").exists(), "the kit must not ship install jobs")
        for name, acc in ACCESS.items():
            if acc.get("install"):
                self.assertTrue(acc["install"].startswith("maintenance/"), name)
                self.assertTrue(acc["install"].endswith(".sbatch"), name)
                a = advice.for_tool(name, "missing", blocked(status="MISSING"), {}, "me", OK)
                self.assertIn("lab's toolbox copy", a["action"], name)

    def test_the_owner_kinds_are_the_three_the_advice_knows(self):
        kinds = {a.get("owner_kind") for a in ACCESS.values()}
        self.assertTrue(kinds <= {"lab", "foreign", "module"}, kinds)


if __name__ == "__main__":
    unittest.main()

"""Guards on setup.py, the setup for someone who does not have Claude.

It cannot be run here: it is interactive, it needs ssh and it writes on the cluster. What is testable
is the part that rots silently. The wizard hard-codes one command line (the smoke job) and one
profile-writing call, and both have to keep agreeing with the rest of the toolbox.

    python -m unittest discover -s tests/unit -v
"""
import ast
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import validate                                             # noqa: E402

SRC = (ROOT / "setup.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)


class ImportTests(unittest.TestCase):
    def test_it_uses_the_standard_library_and_this_kit_only(self):
        """It runs before any virtual environment exists, on whatever Python the person has."""
        allowed = set(sys.stdlib_module_names) | {"plain", "setup_profile"}
        for node in ast.walk(TREE):
            if isinstance(node, ast.Import):
                for n in node.names:
                    self.assertIn(n.name.split(".")[0], allowed, n.name)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                self.assertIn(node.module.split(".")[0], allowed, node.module)

    def test_it_does_not_rewrite_the_profile_template_itself(self):
        """Both this and `python setup_profile.py --netid ...` must produce the same file, so the
        wizard calls the documented path instead of filling the template a second way."""
        self.assertIn("setup_profile.write_profile", SRC)
        self.assertNotIn("__NETID__", SRC)


class StepTests(unittest.TestCase):
    def test_the_announced_number_of_steps_is_the_number_of_steps(self):
        """The banner says "Step n of STEPS"; a step added without touching STEPS lies to the reader."""
        import setup
        calls = [n for n in ast.walk(TREE)
                 if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "step"]
        numbers = sorted(c.args[0].value for c in calls)
        self.assertEqual(numbers, list(range(1, setup.STEPS + 1)))


class SmokeCommandTests(unittest.TestCase):
    def test_the_test_job_it_offers_is_a_valid_seqkit_run(self):
        """The wizard's last step submits a real job from a hard-coded command line. If a parameter
        is renamed, this fails here instead of at the end of somebody's first setup."""
        args = self._smoke_args()
        self.assertIn("seqkit", args)
        self.assertIn("--cpu", args, "the test job must not ask for a GPU on a shared partition")
        params = {}
        for i, a in enumerate(args):
            if a == "-p":
                k, v = args[i + 1].split("=", 1)
                params[k] = v
        problems = validate.validate("seqkit", params)
        self.assertEqual(validate.errors(problems), [], params)

    def test_the_input_file_it_names_is_in_the_kit(self):
        args = self._smoke_args()
        infile = [a.split("=", 1)[1] for a in args if a.startswith("infile=")][0]
        self.assertTrue((ROOT / infile).exists(), infile)

    def _smoke_args(self):
        for node in ast.walk(TREE):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "local"
                    and node.args and isinstance(node.args[0], ast.List)):
                items = [e.value for e in node.args[0].elts if isinstance(e, ast.Constant)]
                if "seqkit" in items:
                    return items
        self.fail("the smoke-test command line is no longer a literal list in setup.py")


class StartHereTests(unittest.TestCase):
    """START_HERE.md walks a lab member through the same steps the wizard prints.

    It said "nine steps" and listed them in the wrong order for a while after step 8 (setup-bin) was
    added, which is how a reader ends up looking for a step that is not there and skipping the one that
    matters. The count is cheap to check, so it is checked.
    """

    def setUp(self):
        self.text = (ROOT / "START_HERE.md").read_text(encoding="utf-8")

    def test_the_numbered_walkthrough_has_exactly_as_many_items_as_the_wizard_has_steps(self):
        import setup
        steps = setup.STEPS
        items = re.findall(r"^(\d+)\. it ", self.text, re.M)
        self.assertEqual([int(i) for i in items], list(range(1, steps + 1)),
                         "START_HERE's list and setup.py's STEPS have drifted apart")

    def test_it_does_not_lead_with_the_optional_gh_command(self):
        """`gh` is not installed by default on any system and nothing in the kit needs it. It was the
        first command a new reader saw, and it failed on a real machine."""
        head = self.text.split("## 2.")[0]
        self.assertNotIn("gh auth login", head)
        self.assertIn("git clone https://github.com/", head)


if __name__ == "__main__":
    unittest.main()

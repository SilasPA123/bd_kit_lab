"""Tests for the `launch.py plan` wiring.

Deliberately narrow: these never call cmd_plan, because cmd_plan builds a real SshTransport. A
"does this flag parse?" test that reaches ssh or sbatch is exactly the accident this project has had
before, so the only thing run as a subprocess here is `--help`, which argparse answers and exits on
before any handler runs.
"""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import launch                                                            # noqa: E402


class Args(object):
    def __init__(self, **kw):
        self.__dict__.update(kw)


class ArgHelperTests(unittest.TestCase):
    def test_param_pairs(self):
        self.assertEqual(launch._params(Args(param=["a=1", "b=x=y"])), {"a": "1", "b": "x=y"})
        self.assertEqual(launch._params(Args(param=None)), {})

    def test_a_param_without_a_value_exits_instead_of_being_dropped(self):
        with self.assertRaises(SystemExit):
            launch._params(Args(param=["oops"]))

    def test_slurm_overrides_only_carry_what_was_given(self):
        self.assertEqual(launch._slurm(Args(partition=None, gres=None, mem=None, time=None, cpu=False)), {})
        self.assertEqual(launch._slurm(Args(partition=None, gres="gpu:a5000:1", mem=None, time="2:00:00",
                                            cpu=False)),
                         {"gres": "gpu:a5000:1", "time": "2:00:00"})

    def test_cpu_sets_the_force_flag_render_sbatch_reads(self):
        self.assertTrue(launch._slurm(Args(partition=None, gres=None, mem=None, time=None,
                                           cpu=True))["_force_cpu"])


class CliTests(unittest.TestCase):
    def help_for(self, *args):
        r = subprocess.run([sys.executable, str(ROOT / "launch.py")] + list(args) + ["--help"],
                           capture_output=True, text=True, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_plan_is_a_subcommand_with_the_same_shape_as_run(self):
        out = self.help_for("plan")
        for flag in ("--param", "--label", "--cpu", "--json", "--quick", "--gres", "--time"):
            self.assertIn(flag, out, flag)
        self.assertNotIn("--submit", out, "plan must not be able to send anything")

    def test_plan_is_listed_next_to_run(self):
        out = self.help_for()
        self.assertIn("plan", out)
        self.assertIn("run", out)


if __name__ == "__main__":
    unittest.main()

"""Run the unit tests and say out loud what did NOT run.

`python -m unittest discover -s tests/unit` ends with "OK (skipped=50)" when FastAPI is not in the
Python being used, and a skip reads like a pass. Those 50 are the whole console: the typed form, the
preflight, the one route that submits, the outputs, the cancel button. On a machine that was just set
up they are precisely the tests nobody has run yet, so a silent skip is the worst possible default.

    python tests/run_tests.py             # run everything, and name what was skipped
    python tests/run_tests.py --strict    # exit non-zero if anything was skipped at all

The console's own Python has FastAPI; the system one usually does not. Create it once by starting the
console (Plain Console.bat, plain-console.command or plain-console.sh) and run this with that Python.
"""
import argparse
import sys
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / "ui" / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--strict", action="store_true", help="a skipped test is a failure")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests" / "unit"))
    res = unittest.TextTestRunner(verbosity=2 if a.verbose else 1).run(suite)

    print()
    print("ran %d, failed %d, errors %d, skipped %d"
          % (res.testsRun, len(res.failures), len(res.errors), len(res.skipped)))
    if res.skipped:
        for reason, n in Counter(r for _t, r in res.skipped).most_common():
            print("  %d skipped: %s" % (n, reason))
        if VENV.exists():
            print("\nThose tests need the console's Python. Run:\n  %s tests/run_tests.py --strict" % VENV)
        else:
            print("\nThose tests need FastAPI, which lives in the console's own virtual environment.\n"
                  "Start the console once (Plain Console.bat, plain-console.command or plain-console.sh),\n"
                  "then run this again with %s" % VENV)
    if res.failures or res.errors:
        return 1
    if a.strict and res.skipped:
        print("\nSTRICT: %d tests did not run, so this is not a pass." % len(res.skipped))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

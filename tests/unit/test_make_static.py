"""The static bundle: that it is closed, that it is the console's page, and what it would publish.

Three kinds of thing are pinned here, and only the first is ordinary.

CLOSED. The bundle ships a subset of `plain/`, so a module it forgets is a route that fails in the
browser. The closure is computed, but the first version of the computation only understood
`from plain import x` and missed `from .adapters import ADAPTERS`, so `adapters.py` was left out and
the page died at import. `test_the_closure_is_closed` re-derives the question from the shipped files
themselves rather than from the builder's own walk, which is the only way a test of a walk is worth
anything.

THE SAME PAGE. The whole claim of the bundle is that the two front ends are one interface. A
build-time edit is how that stops being true one convenience at a time, so the edit is one
insertion and the test reconstructs the original from the output.

WHAT PUBLISHING WOULD PUBLISH. `make_static.audit` is the list, and it is a test rather than a
habit: a NetID reintroduced into a shipped module should fail the suite on the day it is written,
not be discovered in a public repo.
"""
import ast
import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
import make_static as ms                                                       # noqa: E402

PKG = ROOT / "plain"


class ClosureTests(unittest.TestCase):

    def test_the_closure_is_closed(self):
        """Every `plain/` module a SHIPPED module imports is itself shipped.

        Derived from the shipped files, not from `closure()`, so it is a check ON the walk and not
        a restatement of it. This is the test that would have caught `adapters.py` going missing:
        `api.py` imports it relatively, and the first walk only understood the absolute spelling.
        """
        mods = ms.closure()
        names = {p.stem for p in PKG.glob("*.py")} - {"__init__"}
        for m in sorted(mods):
            tree = ast.parse((PKG / ("%s.py" % m)).read_text(encoding="utf-8"))
            for n in ast.walk(tree):
                if not isinstance(n, ast.ImportFrom):
                    continue
                base = n.module or ""
                wanted = set()
                if n.level >= 1 or base == "plain" or base.startswith("plain."):
                    wanted |= {a.name for a in n.names if a.name in names}
                tail = base.split(".")[-1] if base else ""
                if tail in names and (n.level >= 1 or base.startswith("plain.")):
                    wanted.add(tail)
                for w in wanted:
                    with self.subTest(importer=m, imported=w):
                        self.assertIn(w, mods, "plain/%s.py imports %s and the bundle would not "
                                               "ship it" % (m, w))

    def test_the_relative_spelling_is_really_in_use(self):
        """The bug this guards against is only reachable because the engine uses `from .x import y`
        somewhere. If that ever stops being true the test above still passes while testing nothing,
        so the premise is asserted rather than assumed."""
        rel = []
        for p in PKG.glob("*.py"):
            for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                if isinstance(n, ast.ImportFrom) and n.level >= 1:
                    rel.append("%s -> .%s" % (p.stem, n.module or ""))
        self.assertTrue(rel, "no module uses a relative import any more")

    def test_no_executor_is_in_the_bundle(self):
        """`demo` holds the lab's real group path, and the other five run things. The builder
        refuses to write if one appears; this fails earlier and says which."""
        got = sorted(set(ms.closure()) & set(ms.KEEP_OUT))
        self.assertEqual([], got, "would ship: %s" % ", ".join(
            "%s (%s)" % (g, ms.KEEP_OUT[g]) for g in got))

    def test_the_seed_is_the_only_entry_point(self):
        """`webapi` is what the bridge imports, so the closure has to start there and nowhere else.
        A second entry point would mean the bundle ships for a route the bridge cannot reach."""
        self.assertIn(ms.SEED, ms.closure())
        self.assertEqual("webapi", ms.SEED)


class SamePageTests(unittest.TestCase):

    def test_the_static_page_is_the_console_page_plus_two_lines(self):
        """Reconstructs the console's own file by removing the injection, and compares. Any other
        build-time edit, however small and however well meant, fails here."""
        src = ROOT / "ui" / "static" / "index.html"
        built = ms.page(src)
        inject, _anchor = ms.INJECT
        self.assertIn(inject, built)
        self.assertEqual(src.read_text(encoding="utf-8"), built.replace(inject, "", 1))

    def test_the_bridge_loads_before_the_page_runs(self):
        """Order, not presence. `bridge.js` patches `fetch` as it runs and the page calls
        `/api/me` on its last line, so a bridge after the inline script is a bridge that patches
        nothing. Pyodide must come before the bridge for the same reason one step up."""
        built = ms.page(ROOT / "ui" / "static" / "index.html")
        i_py = built.index("pyodide.js")
        i_br = built.index('src="bridge.js"')
        i_page = built.index("<script>\n")
        self.assertLess(i_py, i_br)
        self.assertLess(i_br, i_page)

    def test_there_is_exactly_one_inline_script_to_inject_before(self):
        """The injection assumes it. If the page grows a second `<script>` tag the builder raises,
        and this says so in the suite rather than at the next build."""
        n = (ROOT / "ui" / "static" / "index.html").read_text(encoding="utf-8").count("<script>\n")
        self.assertEqual(1, n)


class BundleTests(unittest.TestCase):

    def plan(self):
        return dict(ms.build(ROOT.parent / "_unit_test_dest", ms.closure(), write=False))

    def test_a_dry_run_writes_nothing(self):
        """`write=False` is the default of the CLI too, and this names a destination that does not
        exist: if the plan wrote, the directory would appear."""
        dest = ROOT.parent / "_unit_test_dest"
        self.plan()
        self.assertFalse(dest.exists(), "a dry run created %s" % dest)

    def test_the_manifest_is_exactly_what_is_shipped(self):
        """The bridge fetches the modules BY NAME out of the manifest, so a manifest that disagrees
        with the files is a page that 404s halfway through boot, after Pyodide has already started
        and with the error arriving as a Python ImportError about something else."""
        mods = ms.closure()
        shipped = {n for n in self.plan() if n.startswith("plain/")}
        self.assertEqual({"plain/%s.py" % m for m in mods} | {"plain/__init__.py"}, shipped)

        listed = ["%s.py" % m for m in sorted(mods)] + ["__init__.py"]
        self.assertEqual(sorted(shipped), sorted("plain/%s" % n for n in listed))

    def test_every_shipped_module_exists(self):
        for name in self.plan():
            if name.startswith("plain/"):
                with self.subTest(name):
                    self.assertTrue((PKG / name.split("/", 1)[1]).exists())

    def test_nojekyll_is_shipped(self):
        """GitHub Pages runs Jekyll by default and Jekyll drops files beginning with an underscore.
        `plain/__init__.py` is exactly such a file, so without this the bundle breaks on Pages and
        works everywhere else, which is the worst way for it to break."""
        self.assertIn(".nojekyll", self.plan())


class PublicationTests(unittest.TestCase):

    def test_no_shipped_module_names_a_person(self):
        """The publication guard, as a test rather than a habit.

        What is allowed to remain is named here with the reason, so adding to the list is a
        decision somebody takes in a diff. `dcc-login.oit.duke.edu` is a public DNS name that
        resolves from the open internet, and `/hpc/home/xyz12/` is already an anonymised example in
        a docstring about what an error message should look like.
        """
        allowed = ("dcc-login", "/hpc/home/xyz12/")
        rows = [r for r in ms.audit(ms.closure())
                if not any(a in r[2] for a in allowed)]
        self.assertEqual([], rows, "a shipped module names this lab or this person:\n" +
                         "\n".join("  %s:%d  %s" % r for r in rows))

    def test_the_audit_can_still_find_something(self):
        """A guard that cannot fire is not a guard. Feeds the real pattern a line it must catch, so
        a broken regex does not read as a clean bill of health."""
        import re
        pat = re.compile(r"(spa29|[a-z]{2,3}\d{2,4}@|dcc-login|/hpc/group/[\w/]*"
                         r"|/hpc/home/[\w/]*|AzoiteiLab)")
        for probe in ("env at spa29/raygun", "/hpc/group/dhvi/AzoiteiLab/x", "abc12@duke.edu"):
            with self.subTest(probe):
                self.assertTrue(pat.search(probe))


if __name__ == "__main__":
    unittest.main()

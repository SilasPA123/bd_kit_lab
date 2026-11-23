"""What the kit is allowed to ship, and what a path it does NOT ship must do.

Two installs the toolbox drives belong to other people: the HBPLUS build and the PyRosetta conda env.
Their paths run through another person's directory, so the path itself carries that person's NetID,
and the kit is handed to colleagues and pushed to GitHub. They are therefore shipped as an empty
string, which is a deliberate marker, not a typo:

    health  -> the tool is `missing`, with an UNSET problem and "ask the lab for it"
    adapter -> refuses to render at all

The refusal is the part that matters. An empty `env_path` rendered naively becomes `/bin/python`,
which EXISTS on the cluster, so the job would run under the wrong interpreter and produce plausible
nonsense instead of failing.

    python -m unittest discover -s tests/unit -v
"""
import json
import os
import re
from fnmatch import fnmatch
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import adapters, advice                                      # noqa: E402
from plain.registry import ACCESS, REGISTRY                             # noqa: E402

#: A directory named like a Duke NetID (two to four letters, then digits) sitting directly under a
#: group directory is a person's own space: /hpc/group/<lab>/<netid>. The kit's own author is a
#: level deeper, under the lab's folder, which is why that one does not match. This cannot tell an
#: invented NetID in a test fixture from a real one, so it is deliberately narrow: `/hpc/home/xyz12`
#: in a fixture is fine, a real group member's directory in a shipped path is not.
NETID_DIR = re.compile(r"/hpc/group/[A-Za-z0-9_]+/[a-z]{2,4}\d{2,5}(?=[/\"'\s]|$)")

UNSHIPPED = {("protonpotts", "hbplus_path"), ("protonpotts_design", "hbplus_path"),
             ("pyrosetta", "env_path")}


def _ignore_patterns():
    """The kit's own .gitignore, so the fallback below does not have to repeat it and drift."""
    text = (ROOT / ".gitignore").read_text(encoding="utf-8")
    return [L.strip() for L in text.splitlines() if L.strip() and not L.startswith("#")]


def _is_local_state(rel, patterns):
    """Would git ignore this? Only the plain forms .gitignore actually uses here: a directory name,
    a `*.ext` glob, or a literal name or path. git remains the authority; this is the fallback."""
    parts = set(rel.parts)
    for pat in patterns:
        if pat.endswith("/"):
            if pat.rstrip("/").split("/")[-1] in parts:
                return True
        elif "*" in pat:
            if fnmatch(rel.name, pat):
                return True
        elif rel.as_posix() == pat or rel.name == pat:
            return True
    return False


def tracked():
    """The files this kit ships: by `git ls-files` when that can answer, by walking the tree when not.

    The fallback is not a nicety. The README now offers a ZIP download as a last resort, and a ZIP has
    no `.git`, so `git ls-files` printed nothing, the scan below ran over zero files, and the test
    PASSED. A guard that passes when it cannot look is worse than no guard. The same happens on a
    machine with no git on the PATH, which on Windows is common enough that someone was going to hit
    it. So: ask git, believe the answer only if it is non-empty, otherwise walk the tree minus
    whatever .gitignore names; and the caller asserts the list is not empty either way.

    The walk has to skip ignored files, not just be tidy: a developer's own `cluster_profile.json`
    holds the real paths, including the ones under another person's directory, and scanning it would
    fail the guard below for a file that is never shipped.
    """
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True)
        files = [ROOT / f for f in out.stdout.split("\n") if f.strip()]
    except (OSError, subprocess.SubprocessError):
        files = []
    if files:
        return files
    patterns = _ignore_patterns()
    return [f for f in ROOT.rglob("*")
            if f.is_file() and ".git" not in f.relative_to(ROOT).parts
            and not _is_local_state(f.relative_to(ROOT), patterns)]


class NetIdTests(unittest.TestCase):
    def test_no_path_inside_another_persons_directory_is_shipped(self):
        """The guard against this coming back. A new tool that needs somebody else's install must
        ship an empty string and ask the lab, not the path."""
        files = tracked()
        self.assertTrue(files, "nothing to scan: a guard that cannot look must not pass")
        self.assertGreater(len(files), 20, "git ls-files found nothing: is this a checkout?")
        hits = []
        for f in files:
            try:
                text = f.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue                                  # binary or unreadable: no path to leak
            for m in NETID_DIR.findall(text):
                hits.append("%s: %s" % (f.relative_to(ROOT), m))
        self.assertEqual(hits, [], "a personal cluster directory is shipped in these files")


class UnshippedPathTests(unittest.TestCase):
    def setUp(self):
        self.prof = json.loads((ROOT / "site_profile.json").read_text())

    def test_the_key_is_present_and_empty_not_deleted(self):
        """Present, so the tool block still documents what it needs; empty, so health can say so.
        A deleted key would make the tool look complete."""
        for tool, key in UNSHIPPED:
            self.assertIn(key, self.prof["tools"][tool], tool)
            self.assertEqual(self.prof["tools"][tool][key], "", "%s.%s" % (tool, key))

    def test_the_note_says_where_to_get_it(self):
        for tool, _key in UNSHIPPED:
            note = " ".join(v for k, v in self.prof["tools"][tool].items() if k.startswith("_"))
            self.assertIn("ask the lab", note.lower(), tool)

    def test_an_adapter_refuses_rather_than_rendering_half_a_command(self):
        with self.assertRaises(KeyError):
            adapters.pyrosetta({"script": "/in/x.py"}, {"env_path": ""}, "/out", {})
        with self.assertRaises(KeyError):
            adapters.protonpotts({"indir": "/in"}, {"hbplus_path": "", "install_path": "/i", "ckpt": "/c"},
                                 "/out", {})

    def test_the_refusal_names_the_profile_key_so_the_console_can_quote_it(self):
        try:
            adapters.pyrosetta({"script": "/in/x.py"}, {"env_path": "  "}, "/out", {})
        except KeyError as exc:
            self.assertEqual(exc.args[0], "tools.pyrosetta.env_path")
        else:
            self.fail("a blank path rendered")

    def test_the_advice_tells_the_person_to_ask_and_where_to_put_the_answer(self):
        a = advice.for_tool("pyrosetta", "missing",
                            [{"key": "env_path", "path": "", "status": "UNSET"}], {}, "me", {"af3"})
        self.assertIn("ask the lab", a["action"])
        self.assertIn("tools.pyrosetta.env_path", a["action"])
        self.assertIsNone(a["path"], "there is no path to show: that is the whole point")
        self.assertNotIn("chmod", a["action"], "nothing is broken and nobody has to change a permission")

    def test_the_cause_calls_hbplus_an_executable_not_a_directory(self):
        """A program name has no generic word in it, so `hbplus_path` fell through to the
        install-directory fallback and the sentence was wrong on the real cluster."""
        a = advice.for_tool("protonpotts", "missing",
                            [{"key": "hbplus_path", "path": "", "status": "UNSET"}], {}, "me", ())
        self.assertIn("executable", a["cause"])

    def test_an_unset_path_outranks_a_merely_missing_one(self):
        """Both are 'missing', but only one of them has an answer the person can act on."""
        probs = [{"key": "install_path", "path": "/x", "status": "MISSING"},
                 {"key": "hbplus_path", "path": "", "status": "UNSET"}]
        self.assertIn("ask the lab", advice.for_tool("protonpotts", "missing", probs, {}, "me", ())["action"])


class Esmfold2PinTests(unittest.TestCase):
    """Who owns the ESMFold2 pin.

    It used to be the profile, and three documents said so. It is now the lab's shared
    `esmfold2_module/esmfold2.lock.json`, and `scripts/fold_esmfold2.py` accepts `--revision` and
    `--esmc-path` for old callers and ignores them. A lab member who believes the profile and edits
    `revision` will see nothing change and conclude the tool is broken, so the wording is pinned here.
    """

    def test_the_script_really_does_ignore_both_arguments(self):
        src = (ROOT / "scripts" / "fold_esmfold2.py").read_text(encoding="utf-8")
        self.assertIn("ignored: the lock file owns them", src,
                      "if the script starts honouring the pins again, every text below has to change back")

    def test_the_access_note_does_not_send_the_person_to_their_profile(self):
        note = ACCESS["esmfold2"]["note"]
        self.assertIn("esmfold2_module", note)
        if "your profile" in note:
            self.assertIn("not in your profile", note,
                          "the profile may only be named to say it is NOT where the pin lives")

    def test_the_catalogue_marks_both_parameters_ignored(self):
        params = REGISTRY["esmfold2"]["params"]
        for key in ("revision", "esmc_path"):
            self.assertIn("IGNORED", params[key], key)

    def test_the_profile_note_says_the_values_are_dead_config(self):
        for name in ("site_profile.json", "cluster_profile.json"):
            prof = json.loads((ROOT / name).read_text(encoding="utf-8"))
            note = prof["tools"]["esmfold2"]["_revision_note"]
            self.assertIn("Dead config", note, name)
            self.assertIn("esmfold2.lock.json", note, name)



class LauncherModeTests(unittest.TestCase):
    """The Unix launchers have to be executable, and they were not.

    They went in as mode 100644 and stayed there for several commits. On Windows nothing shows it:
    core.filemode is false, so a chmod never reaches the index. On macOS the Finder refuses to open
    a .command file without the bit ("you do not have appropriate access privileges"), which is
    exactly the double-click START_HERE.md tells a Mac user to do.

    Unlike the NetID guard above, this one is allowed to be inconclusive: on POSIX the filesystem is
    the authority and is always there, and on Windows the bit has no meaning locally, so git is the
    only source and its absence leaves nothing to check.
    """

    FILES = ("plain-console.sh", "plain-console.command")

    def test_they_are_executable(self):
        if os.name == "posix":
            for name in self.FILES:
                self.assertTrue(os.access(ROOT / name, os.X_OK), name + " is not executable")
            return
        try:
            out = subprocess.run(["git", "ls-files", "-s"] + list(self.FILES),
                                 cwd=ROOT, capture_output=True, text=True)
        except (OSError, subprocess.SubprocessError):
            return
        rows = [L.split() for L in out.stdout.splitlines() if L.strip()]
        if not rows:
            return
        for row in rows:
            self.assertEqual(row[0], "100755", row[-1] + " is mode " + row[0] + " in git")

    def test_the_batch_file_still_has_windows_line_endings(self):
        """cmd.exe reads a .bat line by line and CR is part of the terminator it expects. A file that
        arrives with bare LF breaks in ways that look like the script's own logic.

        This guard exists because an edit to that file quietly rewrote every line to LF and nothing
        in the suite noticed: `.gitattributes` says eol=crlf, which fixes what a fresh CLONE gets
        and does nothing for the working copy somebody is editing.
        """
        raw = (ROOT / "Plain Console.bat").read_bytes()
        self.assertEqual(raw.count(b"\n") - raw.count(b"\r\n"), 0,
                         "Plain Console.bat has bare LF line endings")
        self.assertGreater(raw.count(b"\r\n"), 50, "that file should not be nearly empty either")

    def test_the_batch_file_is_not_marked_executable(self):
        """cmd.exe does not care, and a 100755 .bat only confuses a diff."""
        try:
            out = subprocess.run(["git", "ls-files", "-s", "Plain Console.bat"],
                                 cwd=ROOT, capture_output=True, text=True)
        except (OSError, subprocess.SubprocessError):
            return
        if out.stdout.strip():
            self.assertEqual(out.stdout.split()[0], "100644")

if __name__ == "__main__":
    unittest.main()

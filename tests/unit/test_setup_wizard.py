"""Guards on setup.py, the setup for someone who does not have Claude.

It cannot be run here: it is interactive, it needs ssh and it writes on the cluster. What is testable
is the part that rots silently. The wizard hard-codes one command line (the smoke job) and one
profile-writing call, and both have to keep agreeing with the rest of the toolbox.

    python -m unittest discover -s tests/unit -v
"""
import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import setup                                                           # noqa: E402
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



class PythonBootstrapTests(unittest.TestCase):
    """The wizard and the three launchers all have to name the same Python.

    The launchers can install Python, because they run before one exists. The wizard cannot: it is
    already inside the interpreter that is too old, so all it can do is hand over the same line. If
    the two drift, one of them sends somebody to install something the other will not accept.
    """

    def setUp(self):
        self.bat = (ROOT / "Plain Console.bat").read_text(encoding="utf-8")
        self.sh = (ROOT / "plain-console.sh").read_text(encoding="utf-8")

    def test_every_install_line_the_wizard_can_print_also_appears_in_a_launcher(self):
        import setup
        wanted = {"winget install --id Python.Python.3.12 -e": self.bat,
                  "brew install python@3.12": self.sh,
                  "sudo dnf install -y python3": self.sh,
                  "sudo pacman -S --noconfirm python": self.sh}
        src = ast.unparse(ast.parse((ROOT / "setup.py").read_text(encoding="utf-8")))
        for line, launcher in wanted.items():
            self.assertIn(line, src, "setup.py stopped offering: " + line)
            self.assertIn(line, launcher, "a launcher stopped offering: " + line)
        self.assertTrue(setup.python_install_line.__doc__)

    def test_the_windows_launcher_recovers_the_interpreter_it_just_installed(self):
        """A fresh install is not on an already-open window's PATH, so the launcher has to look
        where winget puts it before telling anyone to reopen anything."""
        self.assertIn("Programs", self.bat)
        self.assertIn("Python3*", self.bat)
        self.assertIn("call :findpy", self.bat, "the probe must be reusable after the install")

    def test_nothing_is_installed_without_being_asked_first(self):
        """Both launchers install software. Neither may do it silently.

        The check has to find the line that RUNS the installer, not the one that prints it for the
        reader: the printed copy comes first, so a naive search finds it and the test passes while
        proving nothing.
        """
        run_bat = re.search(r"^winget install ", self.bat, re.M)
        self.assertIsNotNone(run_bat, "the launcher no longer runs winget")
        self.assertIn("set /p", self.bat[:run_bat.start()],
                      "winget runs before anyone is asked")

        run_sh = re.search(r"^\s*sh -c \"\$INSTALL\"", self.sh, re.M)
        self.assertIsNotNone(run_sh, "the launcher no longer runs the install line")
        self.assertIn("read -r ans", self.sh[:run_sh.start()],
                      "the install line runs before anyone is asked")

    def test_the_shell_launcher_checks_the_debian_venv_package(self):
        """`python3 -m venv` fails on Debian and Ubuntu without python3-venv, and the error it
        prints ("ensurepip is not available") reads like a bug in the kit."""
        self.assertIn("import ensurepip", self.sh)
        self.assertIn("python3-venv", self.sh)
        self.assertIn("import ensurepip", (ROOT / "setup.py").read_text(encoding="utf-8"))


class TranscriptTests(unittest.TestCase):
    """A run that failed has to leave a record, because the window does not keep one.

    Reported 2026-12-08, twice: "agora depois desse erro ele fecha" and then "quando eu dou enter
    ele so fecha". The launcher ends every failing path with `pause`, which reads ONE key from the
    console buffer, and a key typed while the setup was still running is already sitting in it. So
    pause returns at once, the window closes with the diagnosis still on screen, and there is
    nothing left to send anyone. The file does not depend on the window.
    """

    def test_everything_said_is_also_written_down(self):
        body = SRC[SRC.index("def say(msg="):SRC.index("def step(")]
        self.assertIn("record(msg)", body)

    def test_a_log_that_cannot_be_written_is_not_a_reason_to_fail(self):
        """It is a diagnostic. A read-only folder must not be what stops someone setting up."""
        body = SRC[SRC.index("def record(line):"):SRC.index("def say(msg=")]
        self.assertIn("except OSError:", body)
        self.assertIn("pass", body)

    def test_the_log_is_appended_and_the_run_is_stamped(self):
        """Appended, so the failed run before the one that worked is still there to compare; and
        stamped with the commit, so "did you pull?" is answered by the file and not by memory."""
        self.assertIn('open(str(LOG), "a"', SRC)
        self.assertNotIn('open(str(LOG), "w"', SRC)
        self.assertIn("def version():", SRC)
        self.assertIn('record("kit', SRC)

    def test_a_fault_of_its_own_is_recorded_before_it_is_printed(self):
        """Printing first is what loses it: the window can close while the traceback is on screen."""
        tail = SRC[SRC.index('if __name__ == "__main__":'):]
        self.assertIn("except SystemExit:", tail)         # stop() must keep its own exit code
        self.assertIn("record(traceback.format_exc())", tail)
        self.assertLess(tail.index("record(traceback.format_exc())"),
                        tail.index("traceback.print_exc()"))

    def test_the_log_of_a_real_run_is_not_committed(self):
        self.assertIn("setup.log", (ROOT / ".gitignore").read_text(encoding="utf-8"))

    def test_it_writes_what_it_is_given_without_losing_what_was_there(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = setup.LOG
            try:
                setup.LOG = Path(tmp) / "setup.log"
                setup.record("primeira")
                setup.record("segunda")
            finally:
                setup.LOG = real
            self.assertEqual((Path(tmp) / "setup.log").read_bytes(), ("primeira" + chr(10) + "segunda" + chr(10)).encode())


class MacOSTests(unittest.TestCase):
    """"O instalador nao funcionou em dispositivos apple" (2026-12-08), with no message yet, so this
    pins the three things about the macOS path that are checkable from here.
    """

    def test_the_double_click_wrapper_does_not_need_the_other_file_to_be_executable(self):
        """An executable bit is a property of the file system and does not always survive the trip:
        GitHub's zip carries 100755 (checked), but a copy to a USB stick, another unarchiver, or a
        synced share can drop it, and then `exec` is "Permission denied" while `bash` runs it."""
        cmd = (ROOT / "plain-console.command").read_text(encoding="utf-8")
        self.assertIn("exec bash ./plain-console.sh", cmd)
        self.assertNotIn('exec "$(dirname "$0")/plain-console.sh"', cmd)

    def test_both_unix_launchers_are_executable_in_git(self):
        """This is what puts the bit in the zip, so Finder can launch the wrapper at all."""
        out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-s",
                              "plain-console.command", "plain-console.sh"],
                             capture_output=True, text=True)
        rows = [r for r in out.stdout.splitlines() if r.strip()]
        self.assertEqual(len(rows), 2, out.stdout)
        for row in rows:
            self.assertTrue(row.startswith("100755"), row)

    def test_gatekeeper_is_explained_with_both_ways_past_it(self):
        """The first double-click of a downloaded .command is refused by macOS, every time, and that
        is not a fault in the kit. A person who is not told this concludes the installer is broken."""
        doc = (ROOT / "START_HERE.md").read_text(encoding="utf-8")
        self.assertIn("unidentified developer", doc)
        self.assertIn("Open Anyway", doc)
        self.assertIn("bash plain-console.sh", doc)       # the route Gatekeeper does not police
        self.assertIn("chmod +x plain-console.command", doc)
        self.assertIn("xattr -dr com.apple.quarantine", doc)
        # The one thing no installer can do, said as plainly as the Duo approval is said.
        self.assertIn("unavoidable", doc)

    def test_the_windows_launcher_is_named_as_useless_on_a_mac(self):
        """He tried the .bat on the Mac first. Three launchers sit side by side in Finder and the
        folder itself says nothing about which is which; the table is further down the document."""
        doc = (ROOT / "START_HERE.md").read_text(encoding="utf-8")
        self.assertIn("does nothing on a Mac", doc)

    def test_the_mac_placeholder_python3_is_named_as_such(self):
        """macOS answers `command -v python3` whether or not a Python is behind it: /usr/bin/python3
        is a stub that fails until Apple's command line tools are installed. "No Python 3.9 or newer
        was found" is bewildering on a machine where python3 is on PATH."""
        sh = (ROOT / "plain-console.sh").read_text(encoding="utf-8")
        self.assertIn('"$(uname -s)" = "Darwin"', sh)
        self.assertIn("xcode-select --install", sh)


class ZipFolderTests(unittest.TestCase):
    """A kit downloaded as a zip is in a folder called bd_kit_lab-main, and the CLUSTER DIRECTORY
    is named after the folder (`plain/profile.py:63`), so the suffix would travel to the cluster
    and every document about the kit would be wrong about where its code is.

    Seen on 2026-12-08, running from Downloads/bd_kit_lab-main/bd_kit_lab-main. `plain/profile.py`
    says in its own docstring why this is not cosmetic: two copies that disagree about their
    directory is how bd_dualgate came to run bd_dualrfd4's entrypoint.
    """

    def _name(self, folder):
        real = setup.ROOT
        try:
            setup.ROOT = Path("C:/anywhere") / folder
            return setup.repo_dir_name()
        finally:
            setup.ROOT = real

    def test_the_branch_suffix_a_zip_adds_is_offered_without_it(self):
        self.assertEqual(self._name("bd_kit_lab-main"), ("bd_kit_lab-main", "bd_kit_lab"))
        self.assertEqual(self._name("bd_kit_lab-master"), ("bd_kit_lab-master", "bd_kit_lab"))

    def test_a_clone_is_left_exactly_as_it_is(self):
        """A clone's folder name is already the answer, which is the whole point of the default."""
        self.assertEqual(self._name("bd_kit_lab"), ("bd_kit_lab", "bd_kit_lab"))
        self.assertEqual(self._name("bd_kit"), ("bd_kit", "bd_kit"))

    def test_a_name_that_is_only_the_suffix_is_not_eaten(self):
        self.assertEqual(self._name("-main"), ("-main", "-main"))

    def test_the_suffix_is_dropped_without_asking(self):
        """A question whose wrong answer breaks the cluster layout, and whose right answer is always
        the same, is not a question: `-main` is the git branch and someone who has never heard of a
        branch cannot judge it. `setup_profile.py --repo-dir` covers the rare copy that wants its
        own directory."""
        self.assertIn("repo = clean", SRC)
        self.assertNotIn("as the cluster directory instead?", SRC)

    def test_the_document_no_longer_tells_anyone_to_avoid_the_zip(self):
        """It used to say "Clone it, do not download a zip". Nothing in the kit needs git to run,
        so that sent a lab member away from the route that works for them."""
        doc = (ROOT / "START_HERE.md").read_text(encoding="utf-8")
        self.assertNotIn("do not download a zip", doc)
        self.assertIn("Download ZIP", doc)

    def test_the_one_thing_a_zip_costs_is_written_down_in_both_places(self):
        """A zip cannot `git pull`, and that is its only real cost, so both the document and the
        wizard say what to carry across instead of leaving it to be discovered."""
        doc = (ROOT / "START_HERE.md").read_text(encoding="utf-8")
        updating = doc[doc.index("## Updating"):]
        for name in ("cluster_profile.json", "projects/", "outputs/", "uploads/"):
            self.assertIn(name, updating, name)
        self.assertIn('"(zip)" in version()', SRC)

    def test_a_zip_can_say_which_version_it_is(self):
        """A zip has no git in it, so nothing in the folder knows what it is, and two runs of the
        same transcript were in fact two different copies. `git archive` substitutes $Format:...$
        in a file marked `export-subst`, which is the only channel a zip has. Checked here against
        a real archive rather than against the attribute, because the attribute is the easy half."""
        stamp = ROOT / "KIT_VERSION"
        self.assertTrue(stamp.is_file())
        self.assertTrue(stamp.read_text(encoding="utf-8").startswith("$Format:%H %cs$"))
        attrs = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("KIT_VERSION export-subst", attrs)
        out = subprocess.run(["git", "-C", str(ROOT), "check-attr", "export-subst", "KIT_VERSION"],
                             capture_output=True, text=True)
        self.assertIn("export-subst: set", out.stdout)

    def test_the_version_is_on_the_screen_and_not_only_in_the_log(self):
        """It was in the log header only, which is the file nobody opens until something breaks."""
        step1 = SRC[SRC.index("def step1_local_tools():"):SRC.index("def step2_netid():")]
        self.assertIn("version()", step1)

    def test_the_choice_reaches_the_profile_and_is_then_shown(self):
        """Offering it and not passing it would be worse than not asking: the person would believe
        the directory was renamed. And the directory is printed, which it was not before."""
        self.assertIn("write_profile(netid, workdir, key, PROFILE, repo=repo)", SRC)
        self.assertIn('prof["ssh"]["remote_repo_dir"]', SRC)


class ReachTests(unittest.TestCase):
    """Why the host did not answer. Three causes, three actions, and no network in these tests.

    The second machine reached this on 2026-12-08: the host-key step ran, `ssh-keyscan` came back
    empty, and the only thing the wizard could say was "connect the Duke VPN". That is one of three
    possible causes and it is the wrong advice for the other two, so it now checks which.
    """

    def _reach(self, resolve, connect):
        """Run reach() with the network replaced, since a unit suite must not depend on one."""
        real_get, real_conn = setup.socket.gethostbyname, setup.socket.create_connection
        try:
            setup.socket.gethostbyname = resolve
            setup.socket.create_connection = connect
            return setup.reach("dcc-login.oit.duke.edu")
        finally:
            setup.socket.gethostbyname = real_get
            setup.socket.create_connection = real_conn

    def test_a_name_that_does_not_resolve_is_named_as_dns(self):
        def resolve(host):
            raise OSError("getaddrinfo failed")
        ok, why = self._reach(resolve, None)
        self.assertFalse(ok)
        self.assertIn("does not resolve", why)
        self.assertNotIn("VPN", why)          # the VPN is not the fix for a name that is not looked up

    def test_a_port_that_does_not_open_is_the_one_the_vpn_answers(self):
        def connect(addr, timeout=None):
            raise OSError("timed out")
        ok, why = self._reach(lambda host: "152.3.103.254", connect)
        self.assertFalse(ok)
        self.assertIn("VPN", why)
        self.assertIn("port 22", why)

    def test_it_never_claims_the_vpn_is_required(self):
        """It is not. Measured 2026-12-08: this machine reaches dcc-login on port 22 from a home
        Wi-Fi with no VPN adapter active, and the whole session's cluster work goes through it. A
        closed port 22 is this machine or this network, and the VPN is one way around it."""
        self.assertNotIn("you need the Duke VPN", SRC)
        self.assertNotIn("If you are off campus, connect the Duke VPN", SRC)

    def test_a_host_that_answers_says_so_with_the_address(self):
        class Sock(object):
            def close(self):
                pass
        ok, why = self._reach(lambda host: "152.3.103.254",
                              lambda addr, timeout=None: Sock())
        self.assertTrue(ok)
        self.assertIn("152.3.103.254", why)

    def test_the_empty_scan_asks_the_network_before_it_blames_the_vpn(self):
        body = SRC[SRC.index("def learn_host_key(host):"):]
        body = body[:body.index("def ")  if "def " in body[1:] else len(body)]
        self.assertIn("ok, why = reach(host)", SRC)
        self.assertLess(SRC.index("ok, why = reach(host)"), SRC.index("ssh_dir.mkdir"))


class HostKeyTests(unittest.TestCase):
    """The server's own key, which is a different thing from yours and failed as if it were yours.

    Measured on a second machine, 2026-12-08: the wizard created the key correctly, the person
    registered it at the Duke portal and got the confirmation mail, and the connection test still
    said no. The message was `Host key verification failed`, which is ssh refusing to talk to a
    host it does not recognise: it happens BEFORE any key is offered. Every ssh call in this kit
    passes BatchMode=yes, and BatchMode cannot ask "are you sure you want to continue connecting",
    so on a machine with no known_hosts entry there was no way through at all. The first machine
    never saw it because an interactive ssh had written that entry months earlier, by hand.
    """

    def test_every_ssh_call_still_runs_in_batch_mode(self):
        """This is the invariant that makes the rest of this class necessary, not an accident."""
        self.assertIn("BatchMode=yes", SRC)

    def test_the_host_key_is_learned_before_any_key_is_tested(self):
        """Order matters: testing a key first produces a failure about the wrong half of the pair."""
        learn = SRC.index("if not learn_host_key(host):")
        loop = SRC.index("for attempt in range(1, 4):")
        self.assertLess(learn, loop)

    def test_a_host_key_failure_does_not_send_anyone_to_the_key_portal(self):
        """The portal holds YOUR keys. It cannot change the server's, so sending someone there for
        this message sends them to do the one thing that cannot possibly help, three times."""
        self.assertIn("host key verification failed", SRC.lower())
        classify = SRC.index('if "host key verification failed" in low')
        portal = SRC.index("idms-web-selfservice.oit.duke.edu/advanced")
        self.assertLess(classify, portal)

    def test_the_shipped_fingerprints_are_fingerprints(self):
        """They are the trust anchor a fresh machine does not have, so a typo here is not cosmetic:
        a wrong one refuses the real server, and a missing one accepts whatever answers."""
        self.assertTrue(setup.HOST_KEYS, "no host keys shipped")
        for host, keys in setup.HOST_KEYS.items():
            self.assertTrue(keys, host)
            for fp, kind in keys.items():
                self.assertTrue(fp.startswith("SHA256:"), fp)
                self.assertEqual(len(fp), 50, fp)          # SHA256: + 43 base64 chars
                self.assertIn(kind, ("ed25519", "rsa", "ecdsa"), kind)

    def test_the_tool_it_needs_is_one_of_the_tools_it_checks_for(self):
        """ssh-keyscan is a separate executable, and a machine can have ssh without it."""
        self.assertIn('("ssh-keyscan"', SRC)

    def test_known_hosts_is_appended_and_never_written_over(self):
        """That file holds every other host this computer trusts, and the wizard owns none of them."""
        self.assertIn('open(str(known), "a"', SRC)
        self.assertNotIn('open(str(known), "w"', SRC)

    def test_it_writes_the_keys_it_was_given_into_a_home_that_has_no_ssh_directory(self):
        """The behaviour, not the source: a virgin machine has no ~/.ssh at all, and `ssh-keygen -f`
        does not create it either (measured: it fails with "No such file or directory" and names the
        KEY path, which is why this read as a missing key)."""
        line = ("dcc-login.oit.duke.edu ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + "x" * 20)
        fp = next(iter(setup.HOST_KEYS["dcc-login.oit.duke.edu"]))
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            real = setup.os.path.expanduser
            try:
                setup.os.path.expanduser = lambda s: (
                    str(home) + str(s)[1:].replace("/", os.sep) if str(s).startswith("~")
                    else real(s))
                setup.host_is_known = lambda host: False
                setup.scan_host_keys = lambda host: [(line, fp)]
                setup.say = lambda *a, **k: None
                self.assertTrue(setup.learn_host_key("dcc-login.oit.duke.edu"))
            finally:
                setup.os.path.expanduser = real
            written = home / ".ssh" / "known_hosts"
            self.assertTrue(written.exists(), "nothing was written")
            self.assertEqual(written.read_bytes(), (line + chr(10)).encode("utf-8"))


class KeyRegistrationTests(unittest.TestCase):
    """Where a public key has to go on the DCC, which is not where every other cluster puts it.

    The wizard told people to append the key to ~/.ssh/authorized_keys, and that is a no-op on this
    cluster. Read from a login node on 2026-11-19: sshd has
    `AuthorizedKeysCommand /usr/local/bin/ldap-authkey.sh`, whose own header says it reads the
    sshPublicKey attribute from idms-authdir.oit.duke.edu, and `AuthorizedKeysFile` names only
    /var/lib/ssh/%u/authorized_keys and /%u/.ssh/authorized_keys. Neither exists, and neither can be
    created without root, so the home file cannot be the route for anyone. The instruction only
    looked right because the author's key was already in the directory service.

    The registration surface is Duke's account self-service page. These assertions exist so the old
    instruction cannot come back by someone copying it from another cluster's notes.
    """

    PORTAL = "https://idms-web-selfservice.oit.duke.edu/advanced"
    FILES = ("setup.py", "START_HERE.md", "CLAUDE_SETUP_PROMPT.md")

    def test_the_wizard_sends_the_person_to_the_duke_portal(self):
        self.assertIn(self.PORTAL, SRC)
        self.assertIn("Manage Your Public SSH Keys", SRC)

    def test_nothing_tells_anyone_to_append_to_authorized_keys(self):
        """The file may be NAMED, to say it is not the route. It may not be written to."""
        for name in self.FILES:
            text = (ROOT / name).read_text(encoding="utf-8")
            for bad in ("ssh-copy-id", ">> ~/.ssh/authorized_keys"):
                self.assertNotIn(bad, text, name + " still teaches the route that does nothing")

    def test_the_two_documents_agree_with_the_wizard(self):
        for name in ("START_HERE.md", "CLAUDE_SETUP_PROMPT.md"):
            self.assertIn(self.PORTAL, (ROOT / name).read_text(encoding="utf-8"), name)

    def test_it_shows_the_key_instead_of_asking_the_person_to_find_it(self):
        """A page needs the text pasted into it, so the text has to be on screen."""
        self.assertIn('.pub', SRC)
        self.assertIn("read_text", SRC)
        self.assertIn("fingerprint(pub)", SRC)

if __name__ == "__main__":
    unittest.main()

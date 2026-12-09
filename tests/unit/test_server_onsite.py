"""The console, served WITHOUT ssh, because the machine it runs on IS the cluster.

A browser cannot speak ssh (no raw TCP in a web page), so "use the console without installing
anything on my laptop" means running the console where the cluster is and reaching its port through
something that does speak HTTP: an `ssh -L` tunnel, or Open OnDemand. The seams come from
`plain/onsite.py`, vendored from bd_core and tested there. What is tested HERE is this kit's own
wiring of them, which is `ui/server.py` and belongs to this repo.

The load-bearing test is `test_onsite_and_ssh_serve_the_same_run_list`: the same fixture rows, once
through a real `sacct` executable with no ssh anywhere, once through the ssh-mode double, asserted
IDENTICAL. Interchangeability is the entire claim of the module, so it is asserted rather than
described. That needs a `sacct`, so the test puts one on PATH instead of mocking the transport away,
which would have tested nothing about onsite mode at all.

    ui/.venv/Scripts/python tests/run_tests.py --strict
"""
import inspect
import io
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from plain import onsite                                                       # noqa: E402
from plain.transport import FakeTransport, ReadOnlyTransport                    # noqa: E402
from test_api import PROF, SACCT                                               # noqa: E402

TOKEN = "tok"

try:
    from fastapi.testclient import TestClient
    sys.path.insert(0, str(ROOT / "ui"))
    import server as srv
    HAVE_FASTAPI = True
except ImportError:                                                 # pragma: no cover
    HAVE_FASTAPI = False


def needs_console(case):
    """The console's absence is a FAILURE here, never a skip.

    This repo's runner learned that the hard way: without FastAPI it printed `OK (skipped=50)` and
    those 50 were the whole console. A file about one mode of the console must not be able to report
    OK without having run.
    """
    if not HAVE_FASTAPI:
        case.fail("fastapi is not installed, so the console's onsite wiring went UNCHECKED. "
                  "Run this through ui/.venv, which is what tests/run_tests.py does.")


class fake_slurm:
    """Put a real, working `sacct` (plus `squeue` and `sinfo`) on PATH.

    A stub EXECUTABLE and not a patched transport, because the thing under test is that the engine's
    commands run as commands on this machine. The output is `cat` of a file rather than inlined into
    the script, so no shell quoting stands between the fixture and the test.
    """

    def __init__(self, tmp, stdout="", rc=0):
        self.dir, self.out, self.rc = Path(tmp) / "fakebin", stdout, rc

    def __enter__(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        data = self.dir / "sacct.out"
        with io.open(str(data), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(self.out + ("\n" if self.out else ""))
        for name in ("sacct", "squeue", "sinfo"):
            body = "#!/bin/sh\n"
            if name == "sacct":
                body += 'cat "%s"\nexit %d\n' % (str(data).replace("\\", "/"), self.rc)
            p = self.dir / name
            with io.open(str(p), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(body)
            os.chmod(str(p), 0o755)
        self.saved = os.environ.get("PATH", "")
        os.environ["PATH"] = str(self.dir) + os.pathsep + self.saved
        return self

    def __exit__(self, *exc):
        os.environ["PATH"] = self.saved
        return False


def calls_of(fn):
    """Every name this function actually calls, by AST. Its prose is not evidence either way.

    Written after two tests in one day failed on words inside a docstring: a function that
    EXPLAINS `mkdir` is not a function that calls it.
    """
    import ast
    import textwrap
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name):
                names.add(f.id)
            elif isinstance(f, ast.Attribute):
                names.add(f.attr)
    return names


# Calls ONLY, and deliberately not imports: `import stat` would otherwise put the bare name
# "stat" in the result and make "does this follow symlinks with os.stat" unanswerable. An import
# proves nothing on its own; the call is the behaviour.


def handlers_of(fn):
    """The exception types this function catches, by AST, for the same reason as `calls_of`."""
    import ast
    import textwrap
    names = set()
    for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(fn)))):
        if isinstance(node, ast.ExceptHandler) and node.type is not None:
            for sub in ast.walk(node.type):
                if isinstance(sub, ast.Name):
                    names.add(sub.id)
    return names


def onsite_app(prof=None, **kw):
    reader = ReadOnlyTransport(onsite.LocalTransport(prof or PROF, require_slurm=False))
    return srv.create_app(prof or PROF, reader, TOKEN, onsite_mode=True, **kw)


def get(app, path):
    # An explicit loopback base_url: TestClient defaults to http://testserver, and the Host guard
    # correctly answers 403 bad_host for that. Same reason test_server.py passes one.
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        return c.get(path, headers={"x-plain-token": TOKEN})


class ParserTests(unittest.TestCase):
    """What the CLI takes, asked of the parser rather than kept as a second copy in a test."""

    def setUp(self):
        needs_console(self)

    def test_onsite_is_a_flag_and_defaults_off(self):
        self.assertFalse(srv.build_parser().parse_args([]).onsite)
        self.assertTrue(srv.build_parser().parse_args(["--onsite"]).onsite)

    def test_its_help_says_where_it_is_meant_to_run(self):
        help_text = srv.build_parser().format_help()
        for word in ("cluster", "ssh", "Slurm"):
            self.assertIn(word, help_text)

    def test_onsite_and_demo_are_refused_together_with_a_reason(self):
        """Deliberately not an argparse mutually-exclusive group: that prints "not allowed with
        argument", and WHY these two cannot combine is worth a sentence to the person who tried."""
        r = subprocess.run([sys.executable, str(ROOT / "ui" / "server.py"), "--onsite", "--demo"],
                           capture_output=True, text=True, cwd=str(ROOT))
        self.assertEqual(r.returncode, 2)
        self.assertIn("opposites", r.stderr)

    def test_onsite_where_there_is_no_slurm_is_a_sentence_and_not_a_traceback(self):
        """The guard firing is correct. It arriving as a stack trace is not: three attempts on the
        second machine were spent on a message nobody could read, and that is the whole lesson of
        2026-12-08."""
        env = dict(os.environ)
        env["PATH"] = str(Path(sys.executable).parent)      # nothing slurm-ish left on it
        r = subprocess.run([sys.executable, str(ROOT / "ui" / "server.py"), "--onsite",
                            "--no-browser"], capture_output=True, text=True, cwd=str(ROOT), env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("no Slurm", r.stderr)
        self.assertIn("ssh", r.stderr)


class ModeReportedTests(unittest.TestCase):
    """A console must say which mode it is in, for the same reason `demo` does: one that answers
    about the wrong machine without saying so is the one way this could mislead somebody."""

    def setUp(self):
        needs_console(self)

    def _me(self, **kw):
        return get(srv.create_app(PROF, FakeTransport({}), TOKEN, **kw), "/api/me").json()

    def test_api_me_reports_onsite_and_defaults_to_false(self):
        self.assertFalse(self._me()["onsite"])
        self.assertTrue(self._me(onsite_mode=True)["onsite"])

    def test_it_is_a_flag_and_not_guessed_from_the_transport(self):
        """Guessing would make a console handed onsite seams for a test claim to be on the cluster,
        and a console on the cluster handed a wrapped transport claim not to be."""
        src = inspect.getsource(srv.create_app)
        self.assertIn("onsite_mode", src)
        self.assertNotIn("isinstance(transport", src)


class OnsiteRouteTests(unittest.TestCase):
    """Real routes, really served, with the engine running real commands and no ssh anywhere."""

    def setUp(self):
        needs_console(self)
        if not shutil.which("bash"):
            self.fail("bash is not on PATH, so onsite mode's only route to a shell went unchecked. "
                      "Git for Windows ships one at C:/Program Files/Git/usr/bin. Failing rather "
                      "than skipping is deliberate: a skip would report OK about the one channel "
                      "this whole file exists to check.")

    def test_onsite_and_ssh_serve_the_same_run_list(self):
        """The whole claim of `plain/onsite.py`, as one assertion.

        Same fixture rows, two transports, byte-identical JSON. If this ever diverges, every route
        in the console is suspect in onsite mode, because they all read through this one seam.
        """
        with TemporaryDirectory() as tmp:
            with fake_slurm(tmp, stdout=SACCT):
                local = get(onsite_app(), "/api/runs").json()
        over_ssh = get(srv.create_app(PROF, ReadOnlyTransport(FakeTransport({"sacct": SACCT})),
                                      TOKEN), "/api/runs").json()
        self.assertEqual(local["runs"], over_ssh["runs"])
        self.assertEqual(local["total"], over_ssh["total"])
        self.assertEqual(len(local["runs"]), 6)        # the fixture's six, not an empty agreement

    def test_the_kinds_survive_the_local_transport(self):
        """`kind` is the column that says what is really on the cluster, and it is derived from
        WorkDir against the profile's runs dir. Worth naming separately: an empty stdout would make
        the equality above pass while the console showed nothing."""
        with TemporaryDirectory() as tmp:
            with fake_slurm(tmp, stdout=SACCT):
                runs = get(onsite_app(), "/api/runs").json()["runs"]
        by_id = {r["run_id"]: r for r in runs}
        self.assertEqual(by_id["20261109_100000_mpnn"]["kind"], "run")
        self.assertEqual(by_id["20261109_100000_mpnn"]["state"], "COMPLETED")
        self.assertEqual(by_id["job_102"]["kind"], "external")        # another pipeline's job
        self.assertEqual(by_id["job_105"]["kind"], "maintenance")     # plain_* outside the runs dir

    def test_a_failing_command_is_an_api_error_and_not_a_blank_page(self):
        with TemporaryDirectory() as tmp:
            with fake_slurm(tmp, stdout="", rc=1):
                res = get(onsite_app(), "/api/runs")
        self.assertEqual(res.status_code, 502)
        self.assertEqual(res.json()["code"], "sacct_failed")
        # Same code and same status the ssh transport produces for the same refusal
        # (test_server.py:83), so a failure reads identically in either mode.

    def test_the_read_only_transport_still_refuses_a_write_in_this_mode(self):
        """The guard is a wrapper, so it does not care what it wraps. Pinned rather than assumed,
        because this is the mode where a stray write lands on the real filesystem with no scp and
        no sbatch standing in the way."""
        ro = ReadOnlyTransport(onsite.LocalTransport(PROF, require_slurm=False))
        for cmd in ("sbatch job.sbatch", "rm -rf /hpc/group/dhvi", "scancel 1", "echo x > f"):
            with self.assertRaises(PermissionError, msg=cmd):
                ro.run(cmd)


class NotChangedTests(unittest.TestCase):
    """What was deliberately left alone, with the reason, so nobody "fixes" it later."""

    def setUp(self):
        needs_console(self)

    def test_the_bind_is_still_loopback_and_the_guards_are_still_there(self):
        """`ssh -L 8765:localhost:8765 netid@dcc-login` needs NONE of this relaxed: the browser
        connects to the laptop's loopback, the tunnel exits on the cluster's loopback, and the Host
        header is a loopback name either way. Serving the port to the network is a separate decision
        with its own exposure, and running the console on the cluster does not imply it.
        """
        src = inspect.getsource(srv)
        self.assertIn('host="127.0.0.1"', src)
        self.assertIn("bad_host", src)
        self.assertIn("compare_digest", src)        # the per-session token is still required

    def test_onsite_does_not_give_itself_a_staging_directory_when_read_only(self):
        """--read-only means this console changes nothing, HERE included. The onsite branch has its
        own copy of that line, so it has its own chance to get it wrong."""
        src = inspect.getsource(srv.main)
        onsite_branch = src.split("elif a.onsite:")[1].split("else:")[0]
        self.assertIn("None if a.read_only else", onsite_branch)


class KnownGapTests(unittest.TestCase):
    """What onsite mode does NOT cover, recorded so it is read rather than rediscovered.

    The engine's three seams are the whole of `plain/`, and bd_core pins that. A CONSUMER's front
    door is outside it, and this kit's calls ssh directly, so the console is covered and the command
    line is not. Writing the count down makes the limit a fact in the suite instead of a surprise.
    """

    CALLS = ("core.ssh(", "core.scp_up(", "core.scp_down(")

    def _count(self, rel):
        text = (ROOT / rel).read_text(encoding="utf-8")
        return sum(text.count(c) for c in self.CALLS)

    def test_the_cli_still_goes_over_ssh_and_that_is_known(self):
        """`launch.py` ssh's to the login node even when it is run ON the login node. That works,
        given a key, and is wasteful rather than broken. If this number moves, the claim in
        CLAUDE.md and in docs/ONSITE_CONSOLE.md moved with it and both need rewriting.
        """
        self.assertEqual(self._count("launch.py"), 9)
        self.assertEqual(self._count("optimization/backends/plain.py"), 1)

    def test_the_console_has_none_of_its_own(self):
        """The property that makes the console coverable at all: every route reads through the
        transport it was handed, so swapping that one object covers all of them at once."""
        self.assertEqual(self._count("ui/server.py"), 0)

    def test_the_documents_say_so_rather_than_implying_the_cli_works(self):
        for rel in ("CLAUDE.md", "docs/ONSITE_CONSOLE.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("launch.py", text)
            self.assertIn("not covered" if "docs" in rel else "CLI is not", text)


class UdsTests(unittest.TestCase):
    """A port on a multi-user machine cannot be made private, which is what the second review round
    made unavoidable: cookies are not isolated by port, and a token in a URL is a token in argv.
    `--uds` answers the class instead of the instances, by not having a port.

    **What these tests do NOT prove.** `asyncio` has no `create_unix_server` on Windows, so the
    actual bind cannot run on this machine, and no test here claims it does. What is checked is
    every DECISION `prepare_uds` makes, which is where the guarantee is: the directory mode. Serving
    on a socket has to be exercised on the cluster, and `docs/ONSITE_CONSOLE.md` says so rather than
    presenting it as tested. A test that pretended otherwise would be worse than this paragraph.
    """

    def setUp(self):
        needs_console(self)

    def test_a_bare_name_lands_in_a_per_user_directory_and_not_in_the_cwd(self):
        with TemporaryDirectory() as tmp:
            os.environ["XDG_RUNTIME_DIR"] = tmp
            try:
                got = Path(srv.prepare_uds("console.sock"))
            finally:
                del os.environ["XDG_RUNTIME_DIR"]
            self.assertEqual(got.name, "console.sock")
            self.assertTrue(got.parent.name.startswith("plain-console-"))
            self.assertTrue(got.parent.is_dir())            # made, so uvicorn does not have to
            self.assertEqual(got.parent.parent, Path(tmp))

    def test_it_prefers_the_runtime_dir_and_falls_back_to_tmp_not_to_the_home(self):
        """`/tmp` and not `$HOME` deliberately: `/hpc/home` is a networked filesystem, which cannot
        always host a Unix socket, and a socket only needs to be reachable from the node serving
        it. Node-local is the correct scope, not merely the convenient one."""
        src = inspect.getsource(srv.prepare_uds)
        self.assertIn("XDG_RUNTIME_DIR", src)
        self.assertIn('"/tmp"', src)
        self.assertNotIn("expanduser", src)
        self.assertNotIn("Path.home", src)

    def test_an_absolute_path_is_taken_as_given(self):
        with TemporaryDirectory() as tmp:
            want = Path(tmp) / "deep" / "s.sock"
            got = srv.prepare_uds(str(want))
            self.assertEqual(Path(got), want)
            self.assertTrue(want.parent.is_dir())

    def test_a_directory_others_can_write_to_is_refused_and_not_repaired(self):
        """The directory mode IS the guarantee, so a wrong one must stop the server rather than be
        chmod'ed: silently changing a directory this process did not create is the kind of repair
        that breaks something else.

        Asked of the pure function, with no platform patched. The first version of this test set
        `os.name = "posix"`, which mutates the real module and made `pathlib` try to build a
        PosixPath on Windows. A decision that needs the platform faked to be tested belongs
        somewhere else, so it was moved.
        """
        for mode in (0o777, 0o770, 0o750, 0o701):
            said = srv.uds_dir_problem(mode, posix=True)
            self.assertIsNotNone(said, "mode %o was accepted" % mode)
            self.assertIn("somebody else", said)
            self.assertIn("--uds", said)
        self.assertIsNone(srv.uds_dir_problem(0o700, posix=True))
        # Windows has no such mode, and the honest answer there is "this question does not apply",
        # not "yes it is fine": the socket cannot be bound on Windows at all.
        self.assertIsNone(srv.uds_dir_problem(0o777, posix=False))

    def test_the_mode_rule_is_pure_so_it_needs_no_filesystem(self):
        """By AST: the function's docstring NAMES mkdir while explaining the symlink hazard, so a
        text scan fails on the function's own prose. It did, twice, before this was written."""
        touches = calls_of(srv.uds_dir_problem) & {
            "open", "stat", "lstat", "chmod", "mkdir", "unlink", "Path", "os", "exists"}
        self.assertEqual(touches, set(), "the pure rule reaches the filesystem: %s" % touches)

    def test_something_that_is_not_a_socket_in_the_way_is_refused(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "s.sock"
            p.write_text("i am a file", encoding="utf-8")
            with self.assertRaises(SystemExit) as caught:
                srv.prepare_uds(str(p))
            self.assertIn("not a socket", str(caught.exception))
            self.assertTrue(p.exists())                     # and it was not deleted

    def test_a_tcp_onsite_console_says_what_it_is_exposing(self):
        """Opting out of the socket is allowed, because the OnDemand route would need a real port.
        It must not be SILENT about what that costs, and the way back must be named where somebody
        reading the output can act on it."""
        src = inspect.getsource(srv.main)
        tcp_branch = src.split("if uds:")[1].split("    else:")[1]
        self.assertIn("sharing", tcp_branch)
        self.assertIn("--onsite-tcp", tcp_branch)
        self.assertIn("cannot reach", tcp_branch)      # says what the socket would have given

    def test_the_socket_is_the_default_for_onsite_and_the_port_is_opt_in(self):
        """This was the other way round for one commit, and the reason given was that the bind
        cannot be verified on Windows. Onsite mode REFUSES TO START WITHOUT SLURM, so it never runs
        on Windows, and that reason never applied to it. A port on a shared node is reachable by
        every user of that node, so the safe thing has to be what you get without asking.
        """
        src = inspect.getsource(srv.main)
        self.assertIn('if a.onsite and not uds and not a.onsite_tcp:', src)
        self.assertIn('uds = "console.sock"', src)
        # and the opt-out exists, because the OnDemand route would need a real port
        self.assertTrue(srv.build_parser().parse_args(["--onsite", "--onsite-tcp"]).onsite_tcp)
        self.assertIsNone(srv.build_parser().parse_args([]).uds)   # a laptop still gets a port

    def test_the_socket_decision_comes_after_the_slurm_guard(self):
        """Ordering, because the first version got it wrong: on a laptop `--onsite` answered "this
        machine has no Unix sockets", which is true and is not the reason. The reason is that it is
        not the cluster. Measured live the same day: the Slurm sentence is what comes out now.
        """
        src = inspect.getsource(srv.main)
        self.assertLess(src.index("onsite.LocalTransport(prof)"), src.index("uds = a.uds"))

    def test_onsite_tcp_alone_is_refused_because_it_would_do_nothing(self):
        import subprocess
        r = subprocess.run([sys.executable, str(ROOT / "ui" / "server.py"), "--onsite-tcp"],
                           capture_output=True, text=True, cwd=str(ROOT))
        self.assertEqual(r.returncode, 2)
        self.assertIn("only means anything with --onsite", r.stderr)


class UdsOwnershipTests(unittest.TestCase):
    """The third review round, and this one was a real hole rather than a sharpening.

    `/tmp` is world-writable and a uid is public (`id <netid>`), so another user can create
    `/tmp/plain-console-<your uid>` FIRST, owned by them, at mode 0700. The first version chmod'ed
    and **swallowed the failure** (`except OSError: pass`), then checked only the mode, saw 0700 and
    approved. The socket would then be bound inside a directory that user controls: they unlink it,
    bind their own at the same path, and the `ssh -L` on the other end forwards into their socket.
    That is a full MITM of the console, session id and API token included.

    So the rule is owner, symlink and mode, and a chmod that fails is itself a refusal.
    """

    def setUp(self):
        needs_console(self)

    def test_a_directory_owned_by_somebody_else_is_refused(self):
        said = srv.uds_dir_problem(0o700, posix=True, owner=4242, me=1001)
        self.assertIsNotNone(said, "an attacker's own 0700 directory was accepted")
        self.assertIn("4242", said)
        self.assertIn("1001", said)
        self.assertIn("before this console did", said)
        # the mode being right is exactly the case that used to slip through
        self.assertIsNone(srv.uds_dir_problem(0o700, posix=True, owner=1001, me=1001))

    def test_a_symlinked_directory_is_refused_outright(self):
        """`mkdir(parents=True, exist_ok=True)` SUCCEEDS on a symlink that points at an existing
        directory, so without this every later check describes somebody else's directory."""
        said = srv.uds_dir_problem(0o700, posix=True, is_link=True, owner=1001, me=1001)
        self.assertIsNotNone(said)
        self.assertIn("symbolic link", said)

    def test_the_checks_are_ordered_by_severity(self):
        """A symlink is reported as a symlink even when the thing it points at is also wrong, so
        the message names the cause and not a symptom of it."""
        said = srv.uds_dir_problem(0o777, posix=True, is_link=True, owner=4242, me=1001)
        self.assertIn("symbolic link", said)

    def test_nothing_is_modified_before_it_has_been_inspected(self):
        """The fourth review round, and the order was the bug rather than the checks.

        It was mkdir, then `os.chmod`, then look for a symlink. **`os.chmod` FOLLOWS SYMLINKS.** So
        another user symlinks `/tmp/plain-console-<your uid>` at a group-shared directory that YOU
        own, and the chmod succeeds and takes it to 0700, locking the rest of the lab out of it.
        Not a privilege escalation, which is why it reads as harmless, and on `/hpc/group` the
        likelier harm.

        So the directory is created ATOMICALLY at the mode it needs, and a directory that already
        exists is inspected before anything touches it. `os.mkdir` with a mode cannot follow a link
        and cannot land on an existing directory, so a successful mkdir leaves nothing to verify.
        """
        # By AST. A text scan fails on this function's own docstring, which names `os.chmod` while
        # explaining the hazard, and that is the THIRD time in one day the same mistake caught a
        # test of mine. `calls_of` exists for this; reach for it.
        calls = calls_of(srv.prepare_uds)
        self.assertIn("mkdir", calls)
        self.assertNotIn("chmod", calls, "a path-based chmod is back in prepare_uds")
        self.assertIn('os.mkdir(str(d), 0o700)', inspect.getsource(srv.prepare_uds))
        self.assertIn("FileExistsError", handlers_of(srv.prepare_uds))

    def test_the_one_repair_acts_on_a_descriptor_and_not_on_a_path(self):
        """A path can be swapped between the check and the act; a descriptor cannot. So the mode of
        a directory already established to be our own is corrected with `os.fchmod` on the handle
        that was checked, and `O_NOFOLLOW` refuses a symlink in the open itself, which is the
        atomic form of the lstat above it."""
        src = inspect.getsource(srv._verify_existing_uds_dir)
        calls = calls_of(srv._verify_existing_uds_dir)
        self.assertIn("fchmod", calls)
        self.assertNotIn("chmod", calls)
        self.assertIn("fstat", calls)
        self.assertIn("O_NOFOLLOW", src)
        # and the repair happens only after ownership is established
        self.assertLess(src.index("owner == me"), src.index("os.fchmod"))

    def test_it_lstats_rather_than_stats(self):
        """`stat` follows a symlink, which would report the target's owner and mode as if they were
        the directory's own. The distinction is the whole symlink check."""
        calls = calls_of(srv._verify_existing_uds_dir)
        self.assertIn("lstat", calls)
        self.assertNotIn("stat", calls, "a symlink-following stat is in the verification")

    def test_the_check_does_not_apply_on_windows_and_says_so(self):
        """Windows cannot open a directory as a descriptor, so the O_NOFOLLOW open fails with
        EACCES on every existing directory. Found by a test going red rather than by reasoning,
        and `uds_dir_problem(posix=False)` already says the question does not apply there."""
        src = inspect.getsource(srv._verify_existing_uds_dir)
        self.assertLess(src.index("if not posix:"), src.index("os.lstat("))
        with TemporaryDirectory() as tmp:          # an existing dir, which used to raise here
            self.assertIsNone(srv._verify_existing_uds_dir(
                Path(tmp) / "s.sock", Path(tmp), False, None))

    def test_the_socket_path_itself_is_not_followed_either(self):
        with TemporaryDirectory() as tmp:
            src = inspect.getsource(srv.prepare_uds)
            self.assertIn("p.is_symlink()", src)
            self.assertLess(src.index("p.is_symlink()"), src.index("p.unlink()"))

    def test_the_rule_is_still_pure_so_none_of_this_needed_a_fake_filesystem(self):
        """Three refusals were added to it and it still takes only values, which is why every one
        of the tests above is four lines and needs no temporary directory at all."""
        self.assertEqual(calls_of(srv.uds_dir_problem) - {"print"}, set())


class UdsPathShapeTests(unittest.TestCase):
    """Fifth round, and the same symlink MITM re-entered through a path separator.

    `--uds sub/dir/console.sock` needed `/tmp/plain-console-<uid>` and `.../sub` created as
    PARENTS, so outside the ownership checks. The socket itself stayed unreachable, since its own
    directory was still 0700 and that blocks traversal, so this was not round 4's severity. The
    hole was the symlink: the per-uid name is PREDICTABLE, another user pre-creates it pointing
    into a tree they own, `mkdir(parents=True, exist_ok=True)` follows it without a word, and the
    socket's directory is created inside their tree. They cannot enter our 0700 directory, but they
    own its parent, so they can replace the entry whole.

    Refusing the input removes the class. Verifying each component would also work and would mean a
    second place to get this right.
    """

    def setUp(self):
        needs_console(self)

    def test_a_relative_name_with_a_directory_part_is_refused(self):
        for bad in ("sub/console.sock", "a/b/c.sock", "../console.sock", "..", "."):
            with self.subTest(bad):
                with self.assertRaises(SystemExit) as caught:
                    srv.prepare_uds(bad)
                self.assertIn("bare file name", str(caught.exception), bad)

    def test_a_leading_dot_slash_is_the_same_bare_name_and_is_allowed(self):
        """`./console.sock` and `console.sock` name the same file, and pathlib normalises the one
        into the other, so refusing it would be refusing the bare name spelled differently. Checked
        rather than assumed, because my first version of the test above expected a refusal here."""
        self.assertEqual(Path("./console.sock"), Path("console.sock"))
        src = inspect.getsource(srv.prepare_uds)
        self.assertIn('len(p.parts) != 1', src)     # which `./x` satisfies, with parts == ("x",)

    def test_dot_dot_is_not_a_bare_name_however_much_it_looks_like_one(self):
        """pathlib gives `Path("..").name == ".."`, so an earlier version of the check accepted it
        and the socket path became `<base>/plain-console-<uid>/..`, which IS `<base>`. A later
        check refused it by luck. Found by this test, which is the reason it exists."""
        self.assertEqual("..", Path("..").name)                 # the surprising fact itself
        self.assertEqual(("..",), Path("..").parts)
        with self.assertRaises(SystemExit) as caught:
            srv.prepare_uds("..")
        self.assertIn("bare file name", str(caught.exception))

    def test_a_bare_name_is_still_accepted(self):
        """The default, and what the console prints, so this is the path that has to keep working.
        Checked by reaching the next decision rather than by binding anything."""
        src = inspect.getsource(srv.prepare_uds)
        self.assertLess(src.index("bare file name"), src.index("os.mkdir"))
        self.assertIn('len(p.parts) != 1', src)

    def test_no_parent_tree_is_built_any_more(self):
        """The line that made the hole was `d.parent.mkdir(parents=True, exist_ok=True)`. There is
        now exactly one directory this function creates, and it is the one it checks."""
        src = inspect.getsource(srv.prepare_uds)
        self.assertNotIn("parents=True", src)
        self.assertEqual(1, src.count("os.mkdir("))

    def test_an_absolute_path_with_a_missing_parent_is_refused_not_built(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "nope" / "deeper" / "console.sock"
            with self.assertRaises(SystemExit) as caught:
                srv.prepare_uds(str(target))
            said = str(caught.exception)
            self.assertIn("does not exist", said)
            self.assertIn("cannot vouch for", said)
            self.assertFalse((Path(tmp) / "nope").exists(), "it built the tree anyway")

    def test_an_absolute_path_whose_parent_exists_is_served(self):
        """The directory gets created at 0700 by the one verified call, and the socket path comes
        back untouched. Nothing is bound: that is the part this platform cannot do."""
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "ok" / "console.sock"
            self.assertEqual(str(target), srv.prepare_uds(str(target)))
            self.assertTrue((Path(tmp) / "ok").is_dir())

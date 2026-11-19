"""Transport seam between the API and the cluster. Stdlib only.

The API never calls ssh itself, it is handed a Transport. Tests pass a fake one, so no test can ever
reach ssh or sbatch. ReadOnlyTransport wraps a real one for the read-only API (step 1 of
docs/UI_PLAN.md) and refuses anything that is not a known read-only command shape. That check is
defense in depth: the API only builds its commands from constants and validated ids.
"""
import re
from collections import namedtuple

Result = namedtuple("Result", "returncode stdout stderr")


class Transport(object):
    def run(self, cmd, stdin=None):
        """Run `cmd` on the cluster. Returns Result(returncode, stdout, stderr)."""
        raise NotImplementedError


class SshTransport(Transport):
    """Real transport: plain.core.ssh (key auth, BatchMode, stdin sent as UTF-8 bytes)."""

    def __init__(self, prof):
        self.prof = prof

    def run(self, cmd, stdin=None):
        from . import core          # imported here so unit tests never need the adapters loaded
        r = core.ssh(self.prof, cmd, stdin=stdin)
        return Result(r.returncode, r.stdout, r.stderr)


_ALLOWED_PREFIXES = ("squeue ", "sacct ", "sinfo ", "bash -s")
_DEVNULL = re.compile(r"\d?>\s*/dev/null|\d>&\d")     # discarding or merging stderr writes nothing
# A write verb counts only in command position, so reading a file called job.sbatch is fine while
# `sbatch x`, `; rm y` or `$(scancel 1)` are refused. Any redirect (>) is refused outright.
# The lookbehind must NOT contain `/`: with it, `/bin/rm` and `/usr/bin/sbatch` slipped through, which
# is exactly how one would spell them. An explicit directory prefix is therefore matched on purpose,
# while `job.sbatch` stays readable because `.` and `-` still suppress the match.
# This is a deny-list and cannot be complete (`sed -i`, `python -c`, `awk ... print > f` are not
# covered). The real guarantee is _ALLOWED_PREFIXES plus the API building its commands from constants.
_VERBS = ("sbatch|scancel|scontrol|srun|salloc|sbcast|sudo|rm|rmdir|unlink|mkdir|chmod|chown|mv|cp|"
          "ln|touch|truncate|tee|scp|rsync|dd|curl|wget")
_FORBIDDEN = re.compile(r">|(?<![\w.-])(?:/[\w./-]*/)?(?:%s)(?![\w-])" % _VERBS)


class ReadOnlyTransport(Transport):
    """Refuse anything that could write, submit or cancel. Redirects to /dev/null are allowed."""

    def __init__(self, inner):
        self.inner = inner

    @staticmethod
    def _check(text, what):
        bad = _FORBIDDEN.search(_DEVNULL.sub("", text))
        if bad:
            raise PermissionError("read-only transport refused %s containing %r" % (what, bad.group(0)))

    def run(self, cmd, stdin=None):
        if not cmd.startswith(_ALLOWED_PREFIXES):
            raise PermissionError("read-only transport refused command: %r" % cmd[:60])
        self._check(cmd, "a command")
        if stdin is not None:
            self._check(stdin, "a script")
        return self.inner.run(cmd, stdin=stdin)


class FakeTransport(Transport):
    """Test double. `responses` maps a substring of the command or stdin to a stdout string."""

    def __init__(self, responses=None, returncode=0):
        self.responses = responses or {}
        self.returncode = returncode
        self.calls = []

    def run(self, cmd, stdin=None):
        self.calls.append((cmd, stdin))
        hay = cmd + "\n" + (stdin or "")
        for needle, out in self.responses.items():
            if needle in hay:
                return Result(self.returncode, out, "")
        return Result(self.returncode, "", "")

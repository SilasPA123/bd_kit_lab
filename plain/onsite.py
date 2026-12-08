"""The three seams again, for a kit running ON the cluster instead of talking to it. Stdlib only.

Everything the ENGINE does to the cluster goes through exactly three objects, and that was measured
rather than assumed (2026-12-08): inside `plain/`, every `core.ssh`, `core.scp_up` and
`core.scp_down` call outside `core.py` itself is in `SshTransport.run`, `SshWriter`'s five methods
and `SshFetcher.get`. `chain.py` and `outputs.py` import `core` only for `new_run_id`,
`remote_input_path` and `ROOT`, which are pure. So three local implementations are the whole of the
engine, and no other module in `plain/` has to know which mode it is in.

**The scope of that is `plain/`, and the boundary is worth stating because it is easy to overclaim.**
A consumer's own front door may call `core.ssh` straight, and `bd_kit_lab`'s does: `launch.py` has 9
such calls and `optimization/backends/plain.py` one. So a CONSOLE served from the cluster is fully
covered, because every route reads through the transport it was handed, while the CLI still goes over
ssh even when run on the cluster. Routing those 9 through a Writer is a separate change, and it
touches the submit path, so it is not folded in here.

Why anyone would want this: a browser cannot speak ssh (a web page has no raw TCP), so "run the
console without installing anything locally" means running the console where the cluster already is,
and reaching its port through something that does speak HTTP, an Open OnDemand interactive app or an
`ssh -L` tunnel. That second half is not in this file and is not a code problem.

It is NOT called `local.py`: that name is taken by the harvest executor, which is local in the other
sense (it works on files already downloaded to a laptop). `onsite` means on the cluster.

The one hazard this introduces, and the reason the constructor checks something: with ssh, a wrong
profile fails to connect and says so. With a local transport, a `df`, an `ls` or a `squeue` run on
whatever machine the process is on, so a console started in this mode on a laptop would answer every
read about the LAPTOP and label it the cluster. That is the shape of failure this lab keeps paying
for, a confident wrong answer, so `LocalTransport` refuses to exist where there is no Slurm.
"""
import os
import shutil
import subprocess
from pathlib import Path

from . import api
from .outputs import Fetcher
from .submit import SubmitError, Writer
from .transport import Result, Transport

#: What has to be on PATH for this machine to be a Slurm machine at all. `squeue` and not `sbatch`
#: alone: a read-only console never submits, and refusing it on a node that can only read would be
#: refusing the safe half of the mode.
SLURM_MARKERS = ("squeue", "sinfo")


def on_a_slurm_machine():
    return any(shutil.which(exe) for exe in SLURM_MARKERS)


def _refuse_elsewhere(require_slurm):
    """One sentence, used by both classes, because whichever is built first is the one read.

    The console builds the writer before the transport, so a second, terser version of this would
    be the only message anybody ever saw.
    """
    if require_slurm and not on_a_slurm_machine():
        raise RuntimeError(
            "onsite mode found no Slurm on this machine (looked for %s on PATH), so it is almost "
            "certainly not running on the cluster. Every read would then answer about THIS computer "
            "and be labelled as the cluster's. Drop --onsite to go over ssh instead."
            % ", ".join(SLURM_MARKERS))


def _run(cmd, stdin=None, cwd=None, timeout=600):
    """Run `cmd` through bash, the shell the remote end would have used.

    `bash -c` and not `shell=True`: on Windows `shell=True` is cmd.exe, which would mis-parse every
    command this engine writes. The text is the same text that was going to a remote shell, so this
    adds no quoting rule a caller has to learn, and it covers the `bash -s` form too (`core.ssh`
    pipes any command over 4 KB that way, so `cmd` is literally `bash -s` and the script arrives on
    stdin, which the inner bash reads).
    """
    try:
        r = subprocess.run(["bash", "-c", cmd], input=stdin, capture_output=True, text=True,
                           cwd=str(cwd) if cwd else None, timeout=timeout)
    except FileNotFoundError:
        return Result(127, "", "bash is not on PATH, and this mode runs every command through it")
    except subprocess.TimeoutExpired:
        return Result(124, "", "the command did not finish in %ss" % timeout)
    return Result(r.returncode, r.stdout, r.stderr)


class LocalTransport(Transport):
    """Run the engine's read commands on THIS machine, because this machine is the cluster.

    `prof` is accepted and unused, so the two transports are interchangeable at every call site.
    The profile's `ssh` block stops being the truth about how we connect and stays the truth about
    WHO we are, which is what `/api/me` reports.
    """

    def __init__(self, prof=None, require_slurm=True):
        self.prof = prof
        # `require_slurm=False` is for tests, which must be able to build one on a laptop. It is a
        # keyword and not a module switch so that turning it off is visible at the call site.
        _refuse_elsewhere(require_slurm)

    def run(self, cmd, stdin=None):
        return _run(cmd, stdin=stdin)


class LocalWriter(Writer):
    """The same five writes, on this machine. Raises SubmitError exactly where SshWriter does."""

    def __init__(self, prof=None, require_slurm=True):
        self.prof = prof
        _refuse_elsewhere(require_slurm)

    def mkdir(self, path):
        try:
            Path(path).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise SubmitError("mkdir_failed", "could not create %s: %s" % (path, e))

    def upload(self, local, remote, recursive=False):
        """A copy, and a no-op when the two are the same file.

        On the cluster the staging directory and the run directory are on one filesystem, so the
        file a person picked may already BE the destination. `shutil.copyfile` raises SameFileError
        for that, which would turn an input that is already in place into a failed submit.
        """
        src, dst = Path(local), Path(remote)
        try:
            if src.exists() and dst.exists() and os.path.samefile(str(src), str(dst)):
                return
            dst.parent.mkdir(parents=True, exist_ok=True)
            if recursive and src.is_dir():
                shutil.copytree(str(src), str(dst), dirs_exist_ok=True)
            else:
                shutil.copyfile(str(src), str(dst))
        except OSError as e:
            raise SubmitError("upload_failed", "could not copy %s: %s" % (local, e))

    def send(self, run_dir, script, dependency=None):
        """Write job.sbatch and sbatch it, from inside the run directory.

        The file is written by Python rather than by `cat >`, so the bytes are not at the mercy of a
        shell's quoting, and with LF endings explicitly: this kit's rule is that a script reaching
        the cluster is UTF-8 with LF, and that rule exists because a CRLF sbatch fails in ways that
        read like a bad command.
        """
        run = Path(run_dir)
        try:
            run.mkdir(parents=True, exist_ok=True)
            with open(str(run / "job.sbatch"), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(script)
        except OSError as e:
            raise SubmitError("write_failed", "could not write job.sbatch in %s: %s" % (run_dir, e))
        dep = ("--dependency=afterok:%s " % dependency) if dependency else ""
        r = _run("sbatch %sjob.sbatch" % dep, cwd=run)
        if r.returncode:
            raise SubmitError("sbatch_failed", "sbatch refused the job: %s"
                              % ((r.stderr or r.stdout) or "").strip()[:300],
                              "the script is in the plan; nothing was queued")
        return (r.stdout or "").strip()

    def put_text(self, remote_path, text):
        p = Path(remote_path)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(str(p), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        except OSError as e:
            raise SubmitError("write_failed", "could not write %s: %s" % (remote_path, e))

    def cancel(self, job_id):
        r = _run("scancel %s" % str(job_id))
        if r.returncode:
            raise SubmitError("cancel_failed", "scancel refused: %s"
                              % ((r.stderr or r.stdout) or "").strip()[:200])
        return (r.stdout or "").strip()


class LocalFetcher(Fetcher):
    """"Downloading" when both ends are one filesystem: a copy, and never onto itself.

    The caller's refusals are untouched and still carry the weight: `outputs.plan_fetch` only ever
    hands over a path that appeared in the listing this server produced, and the size limit is
    applied before anything is copied. A copy on one filesystem is cheap, which makes the 200 MB
    question less urgent and not pointless: the destination is still a real directory that fills up.
    """

    def __init__(self, prof=None):
        self.prof = prof

    def get(self, remote, local):
        src, dst = Path(remote), Path(local)
        try:
            if src.exists() and dst.exists() and os.path.samefile(str(src), str(dst)):
                return
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(src), str(dst))
        except OSError as e:
            raise api.ApiError("fetch_failed", "could not copy %s: %s" % (src.name, e))

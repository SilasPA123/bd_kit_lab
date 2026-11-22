"""Profile loading, sbatch rendering, and the ssh/scp helpers. Stdlib only (Python 3.7+)."""
import json
import os
import re
import shlex
import subprocess
import time
from pathlib import Path

from .adapters import ADAPTERS
from .registry import REGISTRY

ROOT = Path(__file__).resolve().parent.parent

# A run id becomes a remote directory name AND is interpolated into the string that ssh hands to the
# remote login shell (launch.py `mkdir -p ...`, `cat > .../job.sbatch && cd ... && sbatch`). Anything
# outside this set would be executed there, so it is rejected at the source instead of quoted later.
RUN_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def load_profile(path=None):
    return json.loads(Path(path or ROOT / "cluster_profile.json").read_text())


def _ssh_base(prof):
    s = prof["ssh"]
    key = os.path.expanduser(s.get("key_path", ""))
    return s, (["-i", key] if key else []) + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]


def ssh(prof, remote_cmd, stdin=None):
    """Run a command over ssh.

    stdin is sent as UTF-8 BYTES on purpose: in text mode Python on Windows rewrites every "\\n"
    to "\\r\\n", and sbatch rejects a batch script with DOS line breaks.
    """
    s, opts = _ssh_base(prof)
    r = subprocess.run(["ssh"] + opts + ["%s@%s" % (s["user"], s["host"]), remote_cmd],
                       input=stdin.encode("utf-8") if stdin is not None else None,
                       capture_output=True)
    r.stdout = r.stdout.decode("utf-8", "replace")
    r.stderr = r.stderr.decode("utf-8", "replace")
    return r


def scp_up(prof, local, remote, recursive=False):
    s, opts = _ssh_base(prof)
    cmd = ["scp"] + opts + (["-r"] if recursive else []) + [str(local),
                                                             "%s@%s:%s" % (s["user"], s["host"], remote)]
    return subprocess.run(cmd, capture_output=True, text=True)


def scp_down(prof, remote, local, recursive=False):
    """Copy a remote file here. Reads on the cluster and writes only on this machine."""
    s, opts = _ssh_base(prof)
    cmd = ["scp"] + opts + (["-r"] if recursive else []) + ["%s@%s:%s" % (s["user"], s["host"], remote),
                                                            str(local)]
    return subprocess.run(cmd, capture_output=True, text=True)


def new_run_id(tool, label=None):
    if label is not None and not RUN_LABEL_RE.match(label):
        raise SystemExit("--label must match [A-Za-z0-9][A-Za-z0-9._-]* (it becomes a remote directory "
                         "name and part of an ssh command line), got: %r" % (label,))
    return "%s_%s%s" % (time.strftime("%Y%m%d_%H%M%S"), tool, "_" + label if label else "")


def render_sbatch(tool, params, prof, run_dir, slurm_overrides=None, prelude=None):
    """Return the sbatch script text for one tool step. Pure function: no I/O.

    `prelude` is bash that runs before the tool, and exists for one reason: a chained stage has to
    convert what the stage before it produced into the format this tool reads. It is rendered inside
    the script, visible in the preview, and part of the plan's hash, so it is reviewed with
    everything else. It is NOT a general escape hatch: `plain/chain.py` is the only caller.
    """
    if tool not in ADAPTERS:
        raise SystemExit("tool '%s' has no adapter (wired tools: %s)" % (tool, ", ".join(sorted(ADAPTERS))))
    out = run_dir + "/out"
    body = ADAPTERS[tool](params, prof["tools"][tool], out, prof)
    # CPU-only tools must not hold a GPU: they use the cpu_slurm block and get no --gres.
    wants_gpu = REGISTRY.get(tool, {}).get("gpu", True)
    if (slurm_overrides or {}).pop("_force_cpu", False):
        wants_gpu = False
    sl = dict(prof["slurm"] if wants_gpu else prof.get("cpu_slurm", prof["slurm"]))
    if not wants_gpu:
        sl.pop("gres", None)
        sl.setdefault("mail_user", prof["slurm"].get("mail_user"))
    # The walltime, loosest first. The block's number is one value for 27 tools, so a four minute
    # rfd3 asked for twelve hours and queued behind every slot big enough to hold it; the registry
    # carries the measured time per tool, a site can override it per tool in the profile, and
    # --time wins because the person typing it knows what they are about to run.
    if REGISTRY.get(tool, {}).get("walltime"):
        sl["time"] = REGISTRY[tool]["walltime"]
    if prof["tools"].get(tool, {}).get("time"):
        sl["time"] = prof["tools"][tool]["time"]
    sl.update(slurm_overrides or {})
    rt = prof["runtime"]
    lines = [
        "#!/bin/bash",
        "#SBATCH --job-name=plain_%s" % tool,
        "#SBATCH --partition=%s" % sl["partition"],
    ]
    if sl.get("gres"):
        lines.append("#SBATCH --gres=%s" % sl["gres"])
    lines += [
        "#SBATCH --mem=%s" % sl["mem"],
        "#SBATCH --cpus-per-task=%s" % sl["cpus_per_task"],
        "#SBATCH --time=%s" % sl["time"],
        "#SBATCH --output=%s/slurm_%%j.log" % run_dir,
    ]
    if sl.get("mail_user"):
        lines += ["#SBATCH --mail-user=%s" % sl["mail_user"], "#SBATCH --mail-type=%s" % sl.get("mail_type", "END")]
    lines += [
        "",
        "set -u",
        "FAIL=0",
    ]
    if wants_gpu:
        lines.append("module load %s 2>/dev/null || true" % rt["cuda_module"])
    lines += [
        "export PLAIN_REPO=%s" % prof["ssh"]["remote_repo_dir"],
        "export SCRATCH=%s/%s" % (prof["runs"]["scratch_dir"], os.path.basename(run_dir)),
        'mkdir -p "$SCRATCH" %s' % shlex.quote(out),
        "echo \"== plain step: %s  $(date)\"" % tool,
        "",
    ]
    if prelude:
        lines += ["echo \"== chained input step\""] + list(prelude) + [""]
    lines += [
        body.rstrip(),
        "",
        "rc=$?; [ \"$FAIL\" -ne 0 ] && rc=1",
        "echo \"== finished rc=$rc  $(date)\"",
        "exit $rc",
        "",
    ]
    return "\n".join(lines)


def remote_input_path(run_dir, local):
    """Where an uploaded file param lands: `<run_dir>/inputs/<basename>`.

    One rule, two callers. `prepare_files` does the upload and the rewriting, but `chain.wire`
    renders the input-building prelude BEFORE that happens and has to name the same path, so the
    rule cannot live only inside the loop below. A second copy of it would be two chances to
    disagree about where one file went.
    """
    return "%s/inputs/%s" % (str(run_dir).rstrip("/"), Path(local).name)


def prepare_files(tool, params, prof, run_dir, upload):
    """Rewrite FILE_PARAMS that exist locally to remote paths under run_dir/inputs.

    upload=True copies them with scp; False (dry-run) only rewrites the path.
    """
    fp = getattr(ADAPTERS[tool], "FILE_PARAMS", [])
    pre = getattr(ADAPTERS[tool], "PRECHECK", None)
    if pre:
        pre(params)          # sees the ORIGINAL (local) paths, so it can read input files before they are rewritten
    new = dict(params)
    seen = {}
    for k in fp:
        v = params.get(k)
        if v and Path(v).exists():
            local = Path(v)
            # Every file param lands on inputs/<basename>. Two params with the same basename would
            # silently overwrite each other and both point at the survivor (e.g. bindcraft settings=
            # a/config.json advanced=b/config.json), so refuse instead of uploading the wrong input.
            if seen.get(local.name, str(local)) != str(local):
                raise SystemExit("two file params share the basename %r (%s and %s); they would overwrite "
                                 "each other in %s/inputs. Rename one of them."
                                 % (local.name, seen[local.name], local, run_dir))
            seen[local.name] = str(local)
            # The basename reaches the scp destination, which older scp (pre-OpenSSH 9 SFTP mode) hands
            # to a remote shell. Quoting it would break the newer SFTP mode, so odd names are refused.
            if shlex.quote(local.name) != local.name:
                raise SystemExit("input file name %r contains a space or shell metacharacter; rename it "
                                 "before uploading (param %s)" % (local.name, k))
            remote = remote_input_path(run_dir, local)
            if upload:
                r = scp_up(prof, local, remote, recursive=local.is_dir())
                if r.returncode:
                    raise SystemExit("upload of %s failed: %s" % (local, (r.stderr or "").strip()))
            new[k] = remote
    return new

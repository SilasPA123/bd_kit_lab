#!/usr/bin/env python3
"""Print the bash block that runs one tool, so a pipeline stops hardcoding it.

    python render.py af3 --profile cluster_profile_lean.json --out '$RUN_DIR/AF3/primary' \
        -p inputs='$RUN_DIR/AF3_INPUT/primary' -p shards=4 > stage_af3.sh

The kit submits one sbatch per tool and gets the command from `plain/adapters.py`. The campaign
pipelines run many stages inside one long allocation, so they cannot use that path, and each one
grew its own copy of the same `singularity exec`. This is the seam between the two: the command text
comes from the one adapter, the stage loop stays where it is, and the execution model does not change.

Three things about the output:

* It is DETERMINISTIC. No timestamp, no run id, nothing that varies between two renders of the same
  request. That is what lets you diff it against the command a pipeline runs today and migrate only
  when the two agree, which is the whole safety argument for replacing a working invocation.
* It expects REMOTE paths. `launch.py run` in the kit rewrites local file params to `inputs/` and
  uploads them (`core.prepare_files`); nothing here does, because a pipeline's inputs are already on
  the cluster by the time a stage runs. A local path reaches the job unchanged and the job fails.
* It opens with a guard for the variables the body actually uses, so a stage that forgot to export
  `$SCRATCH` dies in the first second with a sentence, instead of 14 hours in with an empty path.

Render locally at submit time and ship the file with the run. The cluster then needs neither this
library nor a profile, and the block that ran stays next to the run that ran it.
"""
import argparse
import json
import sys
from pathlib import Path

# The parent of the package, not the package: `python plain/render.py` puts plain/ on the path and
# `from plain import core` would then fail. `python -m plain.render` works either way.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from plain import core                      # noqa: E402
from plain.adapters import ADAPTERS         # noqa: E402
from plain.registry import REGISTRY         # noqa: E402

# What a rendered body may expect from the stage that sources it. Checked against the text, not
# assumed: an adapter that never mentions $SCRATCH must not force a stage to invent one.
CONTRACT = (
    ("SCRATCH", ("$SCRATCH", "${SCRATCH"),
     "a writable scratch directory for this step, e.g. export SCRATCH=/cwork/$USER/scratch/<run>"),
    ("PLAIN_REPO", ("$PLAIN_REPO", "${PLAIN_REPO"),
     "the repo directory on the cluster, where scripts/ sits, e.g. export PLAIN_REPO=$REMOTE_REPO"),
)


def _guard(body, tool):
    """Bash that refuses to start when the stage has not honoured the contract."""
    lines = []
    for name, needles, hint in CONTRACT:
        if any(n in body for n in needles):
            lines.append(
                'if [ -z "${%s:-}" ]; then echo "[%s] $%s is not set: %s" >&2; exit 78; fi'
                % (name, tool, name, hint))
    if "FAIL=" in body:
        # The body reports a failed design by setting FAIL=1 and carrying on, so the stage has to
        # start it at 0 and read it afterwards. Defining it here instead would make the block look
        # like it worked while swallowing every failure, which is worse than not running.
        lines.append(
            'if [ -z "${FAIL+x}" ]; then echo "[%s] FAIL is not set: this block records a failed '
            'item with FAIL=1, so set FAIL=0 before it and check it after" >&2; exit 78; fi' % tool)
    return lines


def _reject_local_paths(values):
    """Refuse a path that Windows or Git Bash has already rewritten.

    Rendering happens on the laptop and the text runs on the cluster, so every path here is a
    REMOTE posix path. Git Bash rewrites an argument that looks like one: `--out /R/plain_runs/x`
    arrives as `R:/plain_runs/x`, silently, and the job then writes nowhere. Prefix the command
    with MSYS_NO_PATHCONV=1 (or MSYS2_ARG_CONV_EXCL='*') to stop it.
    """
    for key, v in values:
        if not isinstance(v, str):
            continue
        if len(v) > 1 and v[1] == ":" and v[0].isalpha():
            raise SystemExit(
                "%s looks like a Windows path (%r), not a path on the cluster. Git Bash rewrites "
                "a leading /x/... into x:/...; re-run with MSYS_NO_PATHCONV=1 in front of the "
                "command." % (key, v))
        if "\\" in v and not v.startswith("$"):
            raise SystemExit("%s contains a backslash (%r); cluster paths use forward slashes."
                             % (key, v))


def render(tool, params, prof, out, stamp=None):
    _reject_local_paths([("--out", out)] + [("-p %s" % k, v) for k, v in sorted(params.items())])
    if tool not in ADAPTERS:
        raise SystemExit("'%s' has no adapter. Wired tools: %s" % (tool, ", ".join(sorted(ADAPTERS))))
    if REGISTRY.get(tool, {}).get("driver"):
        raise SystemExit("'%s' is a driver, not one command: it submits other tools in rounds and "
                         "cannot be a block inside a stage." % tool)
    try:
        block = ADAPTERS[tool](params, prof["tools"][tool], out, prof)
    except KeyError as e:
        raise SystemExit("the profile has no tools.%s block (missing key %s). A consumer repo gets "
                         "these from the shared site_profile.json." % (tool, e))
    head = ["# rendered by plain/render.py from plain/adapters.py: %s" % tool,
            "# edit the adapter, never this file: it is regenerated and a local edit is lost."]
    if stamp:
        head.append("# bd_core %s" % stamp)
    return "\n".join(head + [""] + _guard(block, tool) + ["", block.rstrip(), ""]) + "\n"


def _stamp():
    """The vendored core's version, when this runs from a consumer repo that has the stamp."""
    p = Path(__file__).resolve().parent / "CORE_STAMP.json"   # inside the package, beside this file
    if not p.is_file():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    return d.get("source_commit")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tool", help="a wired tool, e.g. af3, esmfold2, mpnn, rfd3")
    ap.add_argument("--profile", required=True, help="the consumer repo's cluster profile JSON")
    ap.add_argument("--out", required=True,
                    help="remote output directory for this step (the stage creates it)")
    ap.add_argument("-p", "--param", action="append", metavar="K=V",
                    help="adapter parameter; repeatable. Paths must already be remote.")
    ap.add_argument("--sbatch", action="store_true",
                    help="render a whole sbatch job instead of a block, via plain.core.render_sbatch "
                         "(for a stage you would rather submit on its own)")
    ap.add_argument("--run-dir", help="with --sbatch: the run directory the job writes under")
    a = ap.parse_args()

    params = {}
    for kv in a.param or []:
        if "=" not in kv:
            raise SystemExit("--param needs key=value, got: " + kv)
        k, v = kv.split("=", 1)
        params[k] = v

    prof = core.load_profile(a.profile)
    if a.sbatch:
        if not a.run_dir:
            raise SystemExit("--sbatch needs --run-dir")
        sys.stdout.write(core.render_sbatch(a.tool, params, prof, a.run_dir))
        return
    sys.stdout.write(render(a.tool, params, prof, a.out, _stamp()))


if __name__ == "__main__":
    main()

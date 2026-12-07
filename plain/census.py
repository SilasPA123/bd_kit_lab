#!/usr/bin/env python3
"""Read-only GPU census across partitions, to run BEFORE anything is submitted.

    python plain/census.py --profile cluster_profile.json
    python plain/census.py --profile cluster_profile.json --partitions dhvi-gpu,dhvi-md-gpu,gpu-common \
        --reserve dhvi-gpu:a6000=1 --want 5000_ada

Why it exists (2026-11-24): jobs were pinned to one GPU type by an explicit --gres and sat in the queue
while other types idled in other partitions. The kit's plan check (`plan._gpu_idle_check`) answers for
ONE partition and ONE type, and `bd_funnel._pick_gres` is skipped whenever --gres is given. Nothing
printed the whole picture, so nobody looked at it.

What this does NOT do: choose, submit, cancel or rewrite anything. It prints a table and exits. Picking
the GPU stays with the person (or the pipeline's own rule), which keeps the lab rule against scripts
that auto-detect and auto-resubmit across the cluster.

One `bash -s` round trip, only `sinfo` and `squeue`, through ReadOnlyTransport. The script contains no
redirect other than to /dev/null, because that transport refuses any `>` in the text it carries.

Three numbers per (partition, type), never merged into one:

    total    GPUs the partition owns, drained and down nodes included
    idle     GPUs free on nodes that can accept work (a down or drained node offers nothing)
    free     idle minus a reserve the CALLER names (`--reserve part:type=N`); the library holds no
             reserve of its own, because who gets a GPU is lab policy and not a fact about the cluster

and PENDING, the jobs of everyone queued for that type, since "idle now" with forty people waiting for
it is not the same as idle with nobody waiting.
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from plain import plan                                    # noqa: E402
from plain.transport import ReadOnlyTransport, SshTransport   # noqa: E402

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_DOWN = ("down", "drain", "fail", "unknown", "maint")


def census_script(partitions, user):
    """One read-only bash script. Tagged lines, `|` delimited, partition on every line.

    The partition name is validated, not quoted: it ends up inside a shell command and a name outside
    this set has no business there.
    """
    for p in list(partitions) + [user]:
        if not _NAME.match(p or ""):
            raise ValueError("refusing %r: not a plain partition or user name" % (p,))
    lines = []
    for p in partitions:
        lines.append('sinfo -h -p %s -O "Gres:60,GresUsed:60,StateLong:24" 2>/dev/null '
                     '| awk \'{print "NODE|%s|"$1"|"$2"|"$3}\' || true' % (p, p))
        lines.append('squeue -h -t PD -p %s -o "PEND|%%P|%%b|%%u|%%i" 2>/dev/null || true' % p)
    lines.append('squeue -h -u %s -t R,PD -o "MINE|%%P|%%b|%%T" 2>/dev/null || true' % user)
    return "\n".join(lines) + "\n"


def parse(text):
    """Tagged lines into {nodes, pending, mine}, each a list of dicts."""
    out = {"nodes": [], "pending": [], "mine": []}
    seen = set()        # one squeue per partition lists a multi-partition job once in EACH, so dedupe by job id
    for line in (text or "").splitlines():
        f = line.split("|")
        if f[0] == "NODE" and len(f) >= 5:
            out["nodes"].append({"partition": f[1], "gres": f[2], "used": f[3], "state": f[4]})
        elif f[0] == "PEND" and len(f) >= 4:
            if len(f) >= 5:
                if f[4] in seen:
                    continue
                seen.add(f[4])
            out["pending"].append({"partition": f[1].rstrip("*"), "gres": f[2], "user": f[3]})
        elif f[0] == "MINE" and len(f) >= 4:
            out["mine"].append({"partition": f[1], "gres": f[2], "state": f[3]})
    return out


def table(facts, partitions, reserve=None):
    """{partition: {type: {total, idle, free, pending, mine_running, mine_pending}}}.

    A node that is down or drained contributes to `total` and never to `idle`. A job asking for a GPU
    with no type counts under the type "any", so it is visible instead of vanishing from the sums.
    """
    reserve = dict(reserve or {})
    res = {p: {} for p in partitions}
    for n in facts["nodes"]:
        live = not any(w in n["state"].lower() for w in _DOWN)
        for t, have in plan._gres_items(n["gres"]):
            slot = res.setdefault(n["partition"], {}).setdefault(t or "any", _slot())
            slot["total"] += have
            if live:
                slot["idle"] += max(0, have - plan._gres_count(n["used"], t))
    for p, types in res.items():
        for t, slot in types.items():
            slot["free"] = max(0, slot["idle"] - reserve.get((p, t), 0))
    # A job may list several partitions ("dhvi-gpu,dhvi-md-gpu"): it waits in each, so it is counted
    # under each one asked about, and a partition nobody asked about never becomes a row of its own.
    for key, rows in (("pending", facts["pending"]), ("mine", facts["mine"])):
        for r in rows:
            for part in r["partition"].split(","):
                if part not in res:
                    continue
                for t, cnt in plan._gres_items(r["gres"]):
                    slot = res[part].setdefault(t or "any", _slot())
                    if key == "pending":
                        slot["pending"] += cnt
                    elif r.get("state") == "RUNNING":
                        slot["mine_running"] += cnt
                    else:
                        slot["mine_pending"] += cnt
    return res


def _slot():
    return {"total": 0, "idle": 0, "free": 0, "pending": 0, "mine_running": 0, "mine_pending": 0}


def render(tab, want=None):
    """Fixed text for a terminal. `want` marks the rows of one GPU type."""
    head = "%-14s %-10s %5s %5s %5s %8s %9s" % ("partition", "type", "total", "idle", "free",
                                                  "pending", "mine r/p")
    lines = [head, "-" * len(head)]
    for p in tab:
        for t in sorted(tab[p]):
            s = tab[p][t]
            mark = "  <-- wanted" if want and t == want else ""
            lines.append("%-14s %-10s %5d %5d %5d %8d %6d/%-2d%s" % (
                p, t, s["total"], s["idle"], s["free"], s["pending"],
                s["mine_running"], s["mine_pending"], mark))
        if not tab[p]:
            lines.append("%-14s %s" % (p, "(no GPU rows: unknown partition, or sinfo returned nothing)"))
    if want:
        where = [(p, tab[p][want]["free"]) for p in tab if want in tab[p] and tab[p][want]["free"] > 0]
        lines.append("")
        lines.append("free %s now: %s" % (want, ", ".join("%s x%d" % w for w in where) or "none"))
    return "\n".join(lines)


def run(prof, partitions, reserve=None, want=None, transport=None):
    """Ask the cluster once and return (table, text). Raises RuntimeError when it cannot be reached."""
    t = transport or ReadOnlyTransport(SshTransport(prof))
    r = t.run("bash -s", stdin=census_script(partitions, prof["ssh"]["user"]))
    if r.returncode != 0:
        raise RuntimeError("census could not run: %s" % (r.stderr or r.stdout).strip()[:200])
    tab = table(parse(r.stdout), partitions, reserve)
    return tab, render(tab, want)


def parse_reserve(items):
    """['dhvi-gpu:a6000=1'] into {('dhvi-gpu', 'a6000'): 1}."""
    out = {}
    for it in items or []:
        m = re.match(r"^([A-Za-z0-9._-]+):([A-Za-z0-9._-]+)=(\d+)$", it)
        if not m:
            raise SystemExit("--reserve wants partition:type=N, got %r" % it)
        out[(m.group(1), m.group(2))] = int(m.group(3))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", required=True, help="the consumer repo's cluster profile JSON")
    ap.add_argument("--partitions", help="comma list; default is the profile's slurm.partition")
    ap.add_argument("--reserve", action="append", help="partition:type=N kept out of `free`; repeatable")
    ap.add_argument("--want", help="a GPU type to highlight and summarise")
    a = ap.parse_args(argv)
    from plain import core
    prof = core.load_profile(a.profile)
    parts = [p for p in (a.partitions or prof["slurm"]["partition"]).split(",") if p]
    try:
        _tab, text = run(prof, parts, parse_reserve(a.reserve), a.want)
    except (RuntimeError, ValueError) as e:
        print("census: %s" % e, file=sys.stderr)
        return 2
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

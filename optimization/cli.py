"""Command line for the optimization module. Standard library only (the plain backend imports this repository's `plain.core`).

    python -m optimization init   --config binder.json --dir runs/binder1
    python -m optimization step   --dir runs/binder1 [--submit]       # one sitting: advance as far as possible; dry run unless --submit
    python -m optimization run    --dir runs/binder1 --submit [--poll 120] [--max-minutes 240] [--until-plateau]
    python -m optimization status --dir runs/binder1
    python -m optimization extend --dir runs/binder1 --rounds 10      # raise the budget, then `run` again (intermittent sweeps)
    python -m optimization retry  --dir runs/binder1                  # after a failed job
    python -m optimization best   --dir runs/binder1 [--n 5] [--min-hamming 3]
    python -m optimization report --dir runs/binder1                  # rewrite designs.csv / trend.csv / best.fasta

Also available as `python launch.py optimize <same arguments>`. `--backend mock` runs the whole loop on a simulated landscape.
Nothing is submitted without --submit.
"""
import argparse
import json
import os
import sys

from .engine import Engine, EngineError


def _backend(a, workdir):
    if a.backend == "mock":
        from .backends.mock import MockBackend
        return MockBackend(workdir, dry_run=not a.submit)
    from .backends.plain import PlainBackend
    return PlainBackend(submit=a.submit, profile=a.profile, verbose=a.verbose)


def _engine(a):
    return Engine.load(a.dir, _backend(a, a.dir))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="optimization", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backend", choices=["plain", "mock"], default="plain")
    ap.add_argument("--profile", help="cluster_profile.json (plain backend)")
    ap.add_argument("--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("init", "step", "run", "status", "extend", "retry", "best", "report"):
        p = sub.add_parser(name)
        p.add_argument("--dir", required=True, help="campaign directory (state.json lives here)")
        if name in ("init", "step", "run"):
            p.add_argument("--submit", action="store_true", help="actually run jobs (default: dry run, nothing starts, state unchanged)")
        if name == "init":
            p.add_argument("--config", required=True)
            p.add_argument("--rounds", type=int, help="override the config's round budget (default 5)")
        if name in ("step", "run"):
            p.add_argument("--force-unlock", action="store_true")
        if name == "run":
            p.add_argument("--poll", type=int, default=120, help="seconds between checks while jobs are running")
            p.add_argument("--max-minutes", type=int, help="stop this sitting after N minutes (state is saved; run again later)")
            p.add_argument("--until-plateau", action="store_true", help="stop as soon as the best has not improved for `patience` rounds")
        if name == "extend":
            p.add_argument("--rounds", type=int, required=True)
        if name == "best":
            p.add_argument("--n", type=int, default=5)
            p.add_argument("--min-hamming", type=int, default=3)
    a = ap.parse_args(argv)
    if a.cmd not in ("init",) and not hasattr(a, "submit"):
        a.submit = False

    if a.cmd == "init":
        with open(a.config, encoding="utf-8") as fh:
            cfg = json.load(fh)
        if a.rounds:
            cfg["rounds"] = a.rounds
        os.makedirs(a.dir, exist_ok=True)
        # init never submits; the backend object is only needed so Engine can be constructed
        a.submit = False
        e = Engine.init(a.dir, cfg, _backend(a, a.dir))
        print("campaign created in %s: %d targets, predictor %s, %d rounds. Next: `step` (dry) then `run --submit`." % (
            a.dir, len(e.st["config"]["targets"]), e.st["config"]["predictor"], e.st["rounds_target"]))
        return 0
    e = _engine(a)
    if a.cmd == "step":
        e.step(force_unlock=a.force_unlock)
    elif a.cmd == "run":
        if a.until_plateau:
            e.set_monitor(stop_on_plateau=True)
        e.run(poll=a.poll, max_minutes=a.max_minutes)
        print(e.status_text())
    elif a.cmd == "status":
        print(e.status_text())
    elif a.cmd == "extend":
        e.extend(a.rounds)
        print("round budget is now %d (closed so far: %d)" % (e.st["rounds_target"], e.st["round"]))
    elif a.cmd == "retry":
        e.retry()
        print("stage reset; run `step`/`run` again")
    elif a.cmd == "best":
        for c in e.shortlist(a.n, a.min_hamming):
            d = c["d"]
            print("%-14s obj %.4f gate=%s round %s limiting=%s His=%d\n  %s" % (d["id"], d["objective"], int(bool(d.get("gate_pass"))), d["round"],
                                                                                d.get("limiting"), d["seq"].count("H"), d["seq"]))
    elif a.cmd == "report":
        e.write_reports()
        print(e.status_text())
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except EngineError as ex:
        sys.exit("error: %s" % ex)

#!/usr/bin/env python3
"""The AND-gate: one design, several targets, ranked by its WEAKEST side. Its own cluster job.

This is pipeline_bdark's combine step (its stage 4.6b) and the only part of that pipeline that is
method rather than plumbing. The question a dual-target binder has to answer is not "how good is its
best side" but "how good is its worst side", because a design that engages target 1 at ipTM 0.9 and
target 2 at 0.2 is a single-target binder with a good story. So:

    weakest = min(metric over every target)        a design passes only if the weakest side passes

Ranking by the mean, or reporting the best number per target separately, is exactly the mistake this
exists to prevent: the two best numbers of a design can come from two different designs' models and
describe no single molecule.

Designs are matched across targets BY FILE STEM, which holds because every target was folded from
the same sequence set, so the input JSON names (and therefore the output names) are the same on both
sides. A design present on one side and missing on the other is reported as incomplete and never
passes: a missing side is not a weak side, it is an unanswered question.

    python3 combine_targets.py --out-dir <run>/out --metric iptm --min-weakest 0.7 \\
        --dir primary=<run1>/out --dir secondary=<run2>/out

Nothing is re-folded and nothing is re-scored: it reads what the predictor stages already wrote,
through the same parser the single-target gate uses.

One thing it checks before comparing anything: that both sides came from the SAME predictor, read
from each run's `plain.json`. min(AF3 0.85, ESMFold2 0.29) is 0.29 whatever the targets are doing,
so a mixed pair quietly turns "weakest target" into "most pessimistic predictor" and the other side
stops being measured. That is the same error as ranking by the best number per target, wearing a
different hat. `--allow-mixed-predictors` exists so it can be done deliberately, never by accident.
Stdlib only.
"""
import argparse
import json
import sys
from pathlib import Path

try:
    from _metrics import FIELDS, cif_metrics
    from _structio import find_structures
except ImportError:                                  # imported as a module from the repo
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _metrics import FIELDS, cif_metrics
    from _structio import find_structures


def design_name(path):
    """The design a prediction belongs to, with the predictor's decorations removed."""
    name = Path(str(path).replace(".gz", "")).stem
    for tail in ("_model", "_seed-1_sample-0"):
        if name.endswith(tail):
            name = name[: -len(tail)]
    return name


def design_key(path):
    """The same name lowercased, to MATCH one design across two predictors.

    The key exists only for matching. What the table REPORTS is design_name, because a lowercased
    id does not join against the other stages, whose reports carry the design's real name: the
    first live gate wrote rfd_6_seq1 for a design every other file calls RFD_6_seq1.
    """
    return design_name(path).lower()


def read_side(label, in_dir, designed_chains):
    """{design key: metrics} for one target's predictions."""
    out = {}
    for p in find_structures(in_dir, patterns=("*.cif", "*.cif.gz"), skip_seed_dirs=True):
        m = cif_metrics(p, designed_chains)
        key = design_key(p)
        # Several models of the same design: keep the best by ipTM, which is the one the predictor
        # itself would rank first. Taking the last file the glob happened to return is not a choice.
        old = out.get(key)
        if old is None or (m.get("iptm") or -1) > (old.get("iptm") or -1):
            out[key] = dict(m, file=p.name, name=design_name(p), label=label)
    return out


def predictor_of(out_dir):
    """Which tool wrote this output directory, or "" when it cannot be told.

    Every stage of a chain writes `plain.json` beside its `out/`, carrying `tool`. So the gate can
    check something it otherwise has to take on trust: that both sides were folded by the SAME
    predictor. It never guesses from the path, and an unknown side is left unchecked rather than
    assumed, because a directory assembled by hand is legitimate and has no plain.json.
    """
    for cand in (Path(out_dir).parent / "plain.json", Path(out_dir) / "plain.json"):
        try:
            return str(json.loads(cand.read_text()).get("tool") or "")
        except (OSError, ValueError, AttributeError):
            continue
    return ""



def _empty(fail, what, advice=""):
    """Report that nothing was kept, as an error or as a result.

    Which one it is depends on whether something downstream was waiting, which only the chain
    knows, so it is passed in. The words differ because the two really are different: "so the next
    stage has no input" is a consequence, and with no next stage it is simply untrue.
    """
    where = sys.stderr if fail else sys.stdout
    print("%s: %s." % ("ERROR" if fail else "NOTE", what), file=where)
    if advice:
        print("  %s." % advice, file=where)

def main():
    ap = argparse.ArgumentParser(description="Rank designs by their weakest target (AND-gate).")
    ap.add_argument("--dir", action="append", default=[], metavar="LABEL=PATH",
                    help="one predictor output directory per target; give it at least twice")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--designed-chains", default="B")
    ap.add_argument("--metric", default="iptm", choices=[f for f in FIELDS if f != "has_clash"])
    ap.add_argument("--min-weakest", type=float, default=0.0,
                    help="a design passes only if its weakest side is at least this (0 = report only)")
    ap.add_argument("--top-n", type=int, default=0)
    ap.add_argument("--fail-if-empty", action="store_true",
                    help="exit non-zero when nothing passes. The chain sets this when a "
                         "later stage depends on this one; on its own, a filter that found "
                         "nothing reports that and exits 0")
    ap.add_argument("--allow-mixed-predictors", action="store_true",
                    help="go ahead even when the sides were folded by different predictors. The "
                         "number it then reports is not a comparison between targets; it exists so "
                         "that a deliberate experiment is possible, never by accident")
    a = ap.parse_args()

    sides = []
    for spec in a.dir:
        if "=" not in spec:
            return _bad("--dir takes LABEL=PATH, got %r" % spec)
        label, path = spec.split("=", 1)
        if not label.strip() or not path.strip():
            return _bad("--dir takes LABEL=PATH, got %r" % spec)
        sides.append((label.strip(), path.strip()))
    if len(sides) < 2:
        return _bad("an AND-gate needs at least two targets; got %d" % len(sides))

    # Same design, same metric, two targets: only comparable if the same predictor produced both.
    # min(AF3 ipTM 0.85, ESMFold2 ipTM 0.29) is 0.29 whatever the targets are, so a mixed pair turns
    # "weakest target" into "most pessimistic predictor" and stops measuring the other side.
    tools = {lab: predictor_of(path) for lab, path in sides}
    known = {lab: t for lab, t in tools.items() if t}
    if len(set(known.values())) > 1:
        detail = ", ".join("%s=%s" % (lab, t) for lab, t in sorted(known.items()))
        if not a.allow_mixed_predictors:
            return _bad("the sides were folded by different predictors (%s), and min() across "
                        "predictors measures the predictor and not the weaker target: this kit's "
                        "ESMFold2 writes a complex ipTM of 0.20 to 0.47 where AF3 writes 0.7 to 0.9 "
                        "for the same complex, so the weakest side would be the ESMFold2 one every "
                        "time. Fold every target with the same predictor, or pass "
                        "--allow-mixed-predictors if you mean it." % detail)
        print("  WARNING: mixed predictors (%s), allowed on purpose. The weakest side below is not "
              "a comparison between targets." % detail)
    elif known:
        print("  predictor:    %s on %d of %d sides"
              % (sorted(set(known.values()))[0], len(known), len(sides)))

    designed = [c.strip() for c in a.designed_chains.split(",") if c.strip()]
    tables = {}
    for label, path in sides:
        tables[label] = read_side(label, path, designed)
        print("  %-12s %d designs from %s" % (label, len(tables[label]), path))
        if not tables[label]:
            return _bad("no .cif files under %s, so target %r has no predictions" % (path, label))

    labels = [lab for lab, _p in sides]
    keys = sorted(set().union(*[set(t) for t in tables.values()]))
    rows = []
    for key in keys:
        # the real name from whichever side has it, never the lowercased matching key
        name = next((tables[lab][key]["name"] for lab in labels if key in tables[lab]), key)
        row = {"design": name, "complete": True, "weakest": None, "weakest_side": "",
               "keep": False, "why": ""}
        vals = []
        for lab in labels:
            m = tables[lab].get(key)
            v = None if m is None else m.get(a.metric)
            row["%s_%s" % (a.metric, lab)] = v
            row["file_" + lab] = "" if m is None else m["file"]
            if v is None:
                row["complete"] = False
            else:
                vals.append((v, lab))
        if not row["complete"]:
            missing = [lab for lab in labels if row.get("%s_%s" % (a.metric, lab)) is None]
            row["why"] = "no %s for %s" % (a.metric, ", ".join(missing))
        else:
            row["weakest"], row["weakest_side"] = min(vals)
            if a.min_weakest > 0 and row["weakest"] < a.min_weakest:
                row["why"] = ("weakest side %s %.3f under %.3g"
                              % (row["weakest_side"], row["weakest"], a.min_weakest))
            else:
                row["keep"] = True
        rows.append(row)

    rows.sort(key=lambda r: (r["weakest"] is None, -(r["weakest"] or 0.0)))
    kept = [r for r in rows if r["keep"]]
    if a.top_n > 0 and len(kept) > a.top_n:
        for r in kept[a.top_n:]:
            r["keep"], r["why"] = False, "outside the best %d by weakest side" % a.top_n
        kept = kept[:a.top_n]

    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cols = (["design", "keep", "why", "weakest", "weakest_side"] +
            ["%s_%s" % (a.metric, lab) for lab in labels] + ["file_" + lab for lab in labels])
    with open(str(out / "combined.tsv"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\t".join(cols) + "\n")
        for r in rows:
            fh.write("\t".join("" if r.get(c) is None else
                               ("%.4f" % r[c] if isinstance(r.get(c), float) else str(r.get(c)))
                               for c in cols) + "\n")
    summary = {"stage": "combine_targets", "metric": a.metric, "targets": labels,
               "min_weakest": a.min_weakest, "total": len(rows), "kept": len(kept),
               "incomplete": sum(1 for r in rows if not r["complete"]),
               "passed": [{"design": r["design"], "weakest": r["weakest"],
                           "weakest_side": r["weakest_side"]} for r in kept]}
    (out / "summary.json").write_text(json.dumps(summary, indent=2), newline="\n")

    print("\n  %d designs, %d pass the AND-gate on %s >= %g (%d incomplete)"
          % (len(rows), len(kept), a.metric, a.min_weakest, summary["incomplete"]))
    for r in kept[:20]:
        print("  [pass] %-40s weakest %s %.3f" % (r["design"], r["weakest_side"], r["weakest"]))
    print("  table: %s" % (out / "combined.tsv"))
    # Passing nothing is a RESULT here, not a failure: what reads a gate's table is usually a
    # person, so exit 0 and let the number speak. The exception is a chain that puts a stage AFTER
    # the gate, and then the chain says so with --fail-if-empty.
    if not kept and a.fail_if_empty:
        _empty(True, "no design passed the AND-gate, so the next stage has no input",
               "the table lists every design with both sides; the weakest side is what to look at")
        return 1
    return 0


def _bad(message):
    print("ERROR: " + message, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

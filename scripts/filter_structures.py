#!/usr/bin/env python3
"""Gate predicted complexes on their own confidence numbers. Runs as its own cluster job.

This is pipeline_opt_v2's stage 4.6 reduced to what this kit can compute today, and it is the stage
that makes a two-predictor funnel possible: screen everything with the cheap predictor, keep the
survivors, and spend the expensive one only on them. Without it the second predictor runs on every
design and the screen bought nothing.

What it gates on: ipTM, mean pLDDT of the DESIGNED chain, the predictor's own ranking score, and
clashes. What it does NOT compute, and therefore does not pretend to filter on: ipSAE, pDockQ and
the Ramachandran outlier fraction. All three exist in opt_v2 (`ipsae_opt.py`, `ramachandran_opt.py`)
and all three need either numpy or another module; a flag here for a number nobody computes would be
a gate that silently passes everything.

Two traps, both of them already paid for in this lab:

- **`seed-*` directories are skipped.** AF3 and AlphaFast write the same prediction again inside
  `seed-N_sample-M/`. Counting those is how a run of 20 designs reports 100 structures, and in
  pipeline_bdark reaching into them would have re-admitted designs that the hotspot stage had
  deliberately rejected and moved away.
- **ipTM of None is not ipTM of zero.** A single-chain fold has no interface, so the value is
  absent, and a gate that read it as 0.0 would reject a monomer for failing a question that was
  never asked. A structure missing a number the gate uses is dropped with that said in the report,
  never silently scored.

With `--inputs-dir` it also writes `keep_inputs/`: the predictor input JSONs of exactly the
survivors, matched by file stem (case-insensitively, because AF3 lowercases the job name it was
given). That directory is what a second predictor stage reads, so the survivors are re-folded rather
than re-screened.

    python3 filter_structures.py --in-dir <prev>/out --out-dir <run>/out \\
        --inputs-dir <prev>/inputs/af3_in --designed-chains B --min-iptm 0.7 --min-plddt 70

Stdlib only.
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

try:
    from _metrics import cif_metrics
    from _structio import find_structures
except ImportError:                                  # imported as a module from the repo
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _metrics import cif_metrics
    from _structio import find_structures

#: What `--rank-by` accepts. Higher is better for all of them, which is why there is no direction
#: flag: a metric where lower is better would need its own entry and its own comparison.
RANKABLE = ("iptm", "plddt", "ptm", "ranking_score")


def collect(in_dir, designed_chains):
    rows = []
    for p in find_structures(in_dir, patterns=("*.cif", "*.cif.gz"), skip_seed_dirs=True):
        m = cif_metrics(p, designed_chains)
        rows.append(dict(m, file=p.name, path=str(p),
                         stem=p.name.replace(".gz", "").rsplit(".", 1)[0]))
    return rows


def apply_gates(rows, gates, no_clash):
    """Mark every row keep/drop. `gates` is {metric: minimum}, only the ones that are switched on."""
    for r in rows:
        why = []
        for key, floor in gates.items():
            val = r.get(key)
            if val is None:
                why.append("no %s in the output, so the %s >= %.3g gate cannot be applied"
                           % (key, key, floor))
            elif val < floor:
                why.append("%s %.3f under %.3g" % (key, val, floor))
        if no_clash and r.get("has_clash"):
            why.append("the predictor reported a clash")
        r["keep"] = not why
        r["why"] = "; ".join(why)
    return rows


COLUMNS = ("file", "keep", "why", "iptm", "plddt", "ptm", "ranking_score", "has_clash", "source")


def _fmt(v):
    return "" if v is None else ("%.4f" % v if isinstance(v, float) else str(v))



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
    ap = argparse.ArgumentParser(description="Keep the predictions that pass a confidence gate.")
    ap.add_argument("--in-dir", required=True, help="the predictor's out directory")
    ap.add_argument("--out-dir", required=True, help="this stage's out directory")
    ap.add_argument("--inputs-dir", default="",
                    help="the predictor input JSONs, so the survivors' inputs can be re-emitted")
    ap.add_argument("--designed-chains", default="B",
                    help="chain(s) the mean pLDDT is taken over (default B, the binder)")
    ap.add_argument("--min-iptm", type=float, default=0.0, help="0 = off")
    ap.add_argument("--min-plddt", type=float, default=0.0, help="0 = off")
    ap.add_argument("--min-ptm", type=float, default=0.0, help="0 = off")
    ap.add_argument("--min-ranking", type=float, default=0.0, help="0 = off")
    ap.add_argument("--no-clash", action="store_true", help="drop anything flagged as clashing")
    ap.add_argument("--top-n", type=int, default=0, help="keep at most this many (0 = all passing)")
    ap.add_argument("--rank-by", default="iptm", choices=RANKABLE)
    ap.add_argument("--fail-if-empty", action="store_true",
                    help="exit non-zero when nothing passes. The chain sets this when a "
                         "later stage depends on this one; on its own, a filter that found "
                         "nothing reports that and exits 0")
    a = ap.parse_args()

    designed = [c.strip() for c in a.designed_chains.split(",") if c.strip()]
    rows = collect(a.in_dir, designed)
    if not rows:
        print("ERROR: no .cif files under %s (outside seed-* directories)" % a.in_dir, file=sys.stderr)
        return 1

    gates = {k: v for k, v in (("iptm", a.min_iptm), ("plddt", a.min_plddt),
                               ("ptm", a.min_ptm), ("ranking_score", a.min_ranking)) if v > 0}
    print("  structures:   %d" % len(rows))
    print("  designed:     chain %s" % ",".join(designed))
    print("  gate:         %s" % (", ".join("%s >= %g" % kv for kv in sorted(gates.items()))
                                  or "nothing switched on, so this only reports and ranks"))
    if a.no_clash:
        print("  clashes:      rejected")
    print("  not computed: ipSAE, pDockQ, Ramachandran outliers (see this script's docstring)")
    rescaled = [r["file"] for r in rows if r.get("plddt_rescaled")]
    if rescaled:
        print("  pLDDT scale:  %d of %d files carried pLDDT on the 0 to 1 scale (this kit's "
              "ESMFold2 driver does) and were multiplied by 100, so a threshold like 70 means the "
              "same thing whichever predictor ran" % (len(rescaled), len(rows)))

    apply_gates(rows, gates, a.no_clash)
    kept = [r for r in rows if r["keep"]]
    kept.sort(key=lambda r: (r.get(a.rank_by) is None, -(r.get(a.rank_by) or 0.0)))
    if a.top_n > 0 and len(kept) > a.top_n:
        for r in kept[a.top_n:]:
            r["keep"] = False
            r["why"] = "outside the best %d by %s" % (a.top_n, a.rank_by)
        kept = kept[:a.top_n]

    out = Path(a.out_dir)
    keep_dir = out / "keep"
    keep_dir.mkdir(parents=True, exist_ok=True)
    for r in kept:
        src = Path(r["path"])
        shutil.copy2(str(src), str(keep_dir / src.name))
        # The sidecars travel with the structure: a kept prediction whose confidence JSON stayed
        # behind cannot be re-scored or re-ranked later, and the next person will not know why.
        for side in sorted(src.parent.glob(src.name.split("_model")[0] + "*.json")):
            shutil.copy2(str(side), str(keep_dir / side.name))

    inputs_copied = 0
    unmatched = []
    if a.inputs_dir:
        in_root = Path(a.inputs_dir)
        by_stem = {}
        for j in sorted(in_root.rglob("*.json")):
            by_stem[j.stem.lower()] = j
        keep_inputs = out / "keep_inputs"
        keep_inputs.mkdir(parents=True, exist_ok=True)
        for r in kept:
            stem = r["stem"].lower()
            hit = by_stem.get(stem) or by_stem.get(stem.split("_model")[0])
            if not hit:
                unmatched.append(r["file"])
                continue
            dest = keep_inputs / hit.parent.name / hit.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(hit), str(dest))
            inputs_copied += 1

    with open(str(out / "report.tsv"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\t".join(COLUMNS) + "\n")
        for r in sorted(rows, key=lambda r: (not r["keep"], r["file"])):
            fh.write("\t".join(_fmt(r.get(c)) for c in COLUMNS) + "\n")
    summary = {"stage": "filter_structures", "total": len(rows), "kept": len(kept),
               "dropped": len(rows) - len(kept), "gate": gates, "rank_by": a.rank_by,
               "top_n": a.top_n, "designed_chains": designed, "keep_dir": str(keep_dir),
               "inputs_copied": inputs_copied, "inputs_unmatched": unmatched,
               "not_computed": ["ipsae", "pdockq", "rama_outlier"]}
    (out / "summary.json").write_text(json.dumps(summary, indent=2), newline="\n")

    print("\n  kept %d of %d -> %s" % (len(kept), len(rows), keep_dir))
    if a.inputs_dir:
        print("  survivor inputs: %d -> %s" % (inputs_copied, out / "keep_inputs"))
        if unmatched:
            print("  WARNING: %d kept structures had no input JSON in %s (%s). A second predictor "
                  "stage would silently skip them." % (len(unmatched), a.inputs_dir,
                                                       ", ".join(unmatched[:5])), file=sys.stderr)
    for r in rows:
        if not r["keep"]:
            print("  [drop] %-50s %s" % (r["file"], r["why"]))
    if not kept:
        # Keeping nothing is an ANSWER: these structures did not meet the threshold. It is a
        # failure only for whatever was going to read the survivors, and only the chain knows
        # whether anything was. opt_v2 ends on this gate, and a FAILED badge on its ordinary
        # outcome teaches you to ignore the badge.
        _empty(a.fail_if_empty,
               "nothing passed the gate, so the next stage has no input" if a.fail_if_empty
               else "nothing passed the gate",
               "the report lists every structure with its numbers; lower the thresholds or look "
               "at the screen first")
        return 1 if a.fail_if_empty else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

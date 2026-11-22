#!/usr/bin/env python3
"""Keep the backbones that actually bind where they were asked to. Runs as its own cluster job.

This is pipeline_opt_v2's hotspot check (its stage between generation and sequence design), and it
is the first filter of a funnel because it is the cheapest one that removes the most work: a
backbone that landed on the other side of the target will burn sequence design and a structure
prediction per sequence before anything notices, and what it produces looks exactly like a result.

The rule, taken from `check_hotspot_contacts_opt.py` rather than reinvented:

- a residue's position is its CA, and a contact is CA to CA within `--cutoff` (6.0 A by default);
- with several hotspots, ANY one of them being contacted is a pass by default (`--min-hotspots 1`).
  Requiring all of them at once is too strict for de novo binders, which commonly bridge one or two
  anchor residues. Raise it when you mean a real patch;
- a hotspot residue that is not in the file is REPORTED and skipped, never counted as a failure.
  Numbering mismatches are common and they are a different problem from a binder that missed. When
  NONE of them is in the file there is nothing to measure at all, and this stage says so and stops
  rather than reporting every design as a miss (which is what it used to do: the denominator
  collapsed to zero and "contacts 0 of the 0 hotspots" read like a verdict about the binder);
- `--target-span LO-HI` is the range of the target the generator was pointed at, and it is what
  makes the two numbering frames line up. A generator does not have to hand the target back with
  the numbering it was given. Verified on this cluster 2026-11-22, by reading existing output rather than guessing: rfd1 PRESERVES it (a run given contig A189-383 wrote chain A as 189-383), while rfd3 and rfd4 both renumber from 1 (rfd3 A403-546 -> 1-144; an rfd4 pMHC run wrote every chain from 1). Mapping by position covers all three without knowing which is which, and the preserved case falls through as the identity.
  The mapping needs no per-generator knowledge, only that the target chain is the same residues in
  the same order, so the n-th residue of the span is the n-th residue of this chain. That is checked
  against the chain's own length, never assumed;
- `--anchors` are binder residues that must themselves be near the target, which is the other half
  of the opt_v2 check (a fixed motif that has to stay at the interface).

Every input is written to `report.tsv` with its distances, whether it was kept and why not, so the
threshold can be argued with afterwards. The survivors are COPIED into `keep/` (not symlinked: the
next stage uploads or reads them, and a dangling link inside a job is a worse failure than a few
megabytes). Exit code is 1 when nothing survived, which stops the chain instead of handing
ProteinMPNN an empty directory and letting it exit 0 with no sequences.

    python3 filter_backbones.py --in-dir <prev>/out --out-dir <run>/out \\
        --hotspots A384,A408 --cutoff 6.0 --target-chain A --binder-chain B

Stdlib only.
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

try:
    from _structio import ca_coords, chain_lengths, find_structures, nearest, read_atoms
except ImportError:                                  # imported as a module from the repo
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _structio import ca_coords, chain_lengths, find_structures, nearest, read_atoms

HOT = re.compile(r"^\s*([A-Za-z]?)\s*(-?\d+)\s*$")


def parse_residues(text, default_chain):
    """"A384, 408" -> [("A", 384), ("A", 408)]. A bare number takes the default chain."""
    out = []
    for part in re.split(r"[,\s]+", str(text or "").replace("[", "").replace("]", "")):
        if not part:
            continue
        m = HOT.match(part)
        if not m:
            raise SystemExit("cannot read %r as a residue: write them like A384,A408" % part)
        out.append((m.group(1) or default_chain, int(m.group(2))))
    return out


def parse_span(text):
    """"403-546" -> (403, 546). Empty -> None."""
    s = str(text or "").strip()
    if not s:
        return None
    m = re.match(r"^(-?\d+)\s*[-:]\s*(-?\d+)$", s)
    if not m or int(m.group(1)) > int(m.group(2)):
        raise SystemExit("cannot read %r as a target span: write it like 403-546" % s)
    return int(m.group(1)), int(m.group(2))


def map_hotspots(hotspots, target_nums, span, target_chain):
    """Translate hotspot numbers from the target FILE's numbering into this structure's.

    Returns (mapped, note). `mapped` is [(chain, number_to_look_up, label_to_report)] and `note` is
    one line for the log, empty when no mapping was needed.

    The brief says A522 because that is a residue of the target file. The structure measured here is
    the generator's output, and RFD3 renumbers the target chain from 1, so A522 exists in neither
    file nor measurement. Mapping by POSITION is what connects them: the target chain is the same
    residues in the same order, so the n-th residue of the designed span is the n-th residue here.
    The count is checked first, because a guessed offset would measure the wrong residues and still
    write a report that looks exactly like a real one.
    """
    plain = [(c, n, "%s%d" % (c, n)) for c, n in hotspots]
    if not span or not target_nums:
        return plain, ""
    lo, hi = span
    want = hi - lo + 1
    if len(target_nums) != want:
        return plain, ("NOTE: the span %d-%d is %d residues but chain %s here has %d, so the "
                       "hotspot numbers are used as they are and not mapped."
                       % (lo, hi, want, target_chain, len(target_nums)))
    if target_nums == list(range(lo, hi + 1)):
        return plain, ""                        # the generator kept the numbering: nothing to do
    mapped = []
    for chain, num in hotspots:
        if chain != target_chain or not (lo <= num <= hi):
            mapped.append((chain, num, "%s%d" % (chain, num)))
            continue
        mapped.append((chain, target_nums[num - lo], "%s%d" % (chain, num)))
    return mapped, ("NOTE: chain %s is numbered %d-%d here and %d-%d in the brief, so the hotspots "
                    "were mapped by position: %s"
                    % (target_chain, target_nums[0], target_nums[-1], lo, hi,
                       ", ".join("%s -> %s%d" % (lab, c, n) for c, n, lab in mapped)))


def judge(path, hotspots, anchors, target_chain, binder_chain, cutoff, min_hotspots, span=None):
    """Measure one structure. Returns a row for the report, with `keep` and `why`."""
    atoms = read_atoms(path)
    lengths = chain_lengths(atoms)
    target = ca_coords(atoms, target_chain)
    binder = ca_coords(atoms, binder_chain)
    row = {"file": Path(path).name, "path": str(path),
           "target_len": lengths.get(target_chain, 0), "binder_len": lengths.get(binder_chain, 0),
           "contacted": 0, "missing": 0, "present": 0, "target_range": "", "note": "",
           "min_dist": "", "distances": "", "keep": False, "why": ""}
    if not target or not binder:
        row["why"] = ("chain %s or %s has no CA atoms (chains found: %s)"
                      % (target_chain, binder_chain, ",".join(sorted(lengths)) or "none"))
        return row

    nums = sorted(target)
    row["target_range"] = "%d-%d" % (nums[0], nums[-1])
    mapped, note = map_hotspots(hotspots, nums, span, target_chain)
    row["note"] = note

    dists, missing, contacted = [], 0, 0
    for chain, num, label in mapped:
        if chain != target_chain:
            # A hotspot on another chain is a question this filter cannot answer, and answering it
            # as "no contact" would reject every design for a typo in the chain letter.
            missing += 1
            dists.append("%s:other-chain" % label)
            continue
        coord = target.get(num)
        if coord is None:
            missing += 1
            dists.append("%s:absent" % label)
            continue
        _, d = nearest(coord, binder)
        dists.append("%s:%.2f" % (label, d))
        if d <= cutoff:
            contacted += 1
    row["contacted"], row["missing"] = contacted, missing
    row["present"] = len(mapped) - missing
    row["distances"] = " ".join(dists)
    numeric = [float(x.split(":")[1]) for x in dists if not x.split(":")[1][0].isalpha()]
    row["min_dist"] = "%.2f" % min(numeric) if numeric else ""

    anchor_bad = []
    for chain, num in anchors:
        coord = ca_coords(atoms, chain).get(num)
        if coord is None:
            anchor_bad.append("%s%s absent" % (chain, num))
            continue
        _, d = nearest(coord, target)
        if d > cutoff:
            anchor_bad.append("%s%s is %.2f A from the target" % (chain, num, d))

    if hotspots and not row["present"]:
        # Not a verdict about this design. Kept separate from a miss so that `main` can refuse to
        # judge at all instead of dropping everything for a numbering mismatch.
        row["why"] = ("none of the hotspots (%s) is a residue of chain %s in this file, which is "
                      "numbered %s, so there was nothing to measure"
                      % (", ".join(lab for _, _, lab in mapped), target_chain, row["target_range"]))
    elif hotspots and contacted < min_hotspots:
        row["why"] = ("contacts %d of the %d hotspots present within %.1f A, needs %d"
                      % (contacted, row["present"], cutoff, min_hotspots))
    elif anchor_bad:
        row["why"] = "anchor residues not at the interface: " + "; ".join(anchor_bad)
    else:
        row["keep"] = True
    return row


COLUMNS = ("file", "keep", "why", "contacted", "present", "missing", "min_dist", "binder_len",
           "target_len", "target_range", "distances")


def write_report(rows, out_dir, meta):
    out = Path(out_dir)
    with open(str(out / "report.tsv"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\t".join(COLUMNS) + "\n")
        for r in rows:
            fh.write("\t".join(str(r.get(c, "")) for c in COLUMNS) + "\n")
    kept = [r for r in rows if r["keep"]]
    summary = dict(meta, total=len(rows), kept=len(kept), dropped=len(rows) - len(kept),
                   kept_files=[r["file"] for r in kept])
    (out / "summary.json").write_text(json.dumps(summary, indent=2), newline="\n")
    return summary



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
    ap = argparse.ArgumentParser(description="Keep backbones that contact the hotspots.")
    ap.add_argument("--in-dir", required=True, help="directory of backbones (PDB or CIF)")
    ap.add_argument("--out-dir", required=True, help="this stage's out directory")
    ap.add_argument("--hotspots", default="", help="target residues, e.g. A384,A408")
    ap.add_argument("--anchors", default="", help="binder residues that must be at the interface")
    ap.add_argument("--cutoff", type=float, default=6.0, help="CA to CA contact distance, A")
    ap.add_argument("--min-hotspots", type=int, default=1,
                    help="how many hotspots must be contacted (default 1: any of them)")
    ap.add_argument("--target-span", default="",
                    help="the range of the target the generator was pointed at, e.g. 403-546. The "
                         "hotspots are then mapped onto this structure by position, which is what "
                         "makes them mean the same residues after a generator renumbers the target")
    ap.add_argument("--target-chain", default="A")
    ap.add_argument("--binder-chain", default="B")
    ap.add_argument("--max-keep", type=int, default=0,
                    help="keep at most this many, closest first (0 = all that pass)")
    ap.add_argument("--fail-if-empty", action="store_true",
                    help="exit non-zero when nothing passes. The chain sets this when a "
                         "later stage depends on this one; on its own, a filter that found "
                         "nothing reports that and exits 0")
    a = ap.parse_args()

    hotspots = parse_residues(a.hotspots, a.target_chain)
    anchors = parse_residues(a.anchors, a.binder_chain)
    span = parse_span(a.target_span)
    files = find_structures(a.in_dir)
    if not files:
        print("ERROR: no structure files under %s" % a.in_dir, file=sys.stderr)
        return 1

    out = Path(a.out_dir)
    keep_dir = out / "keep"
    keep_dir.mkdir(parents=True, exist_ok=True)

    print("  backbones:    %d" % len(files))
    print("  hotspots:     %s" % (", ".join("%s%d" % h for h in hotspots) or "none given"))
    print("  rule:         at least %d within %.1f A (CA to CA)" % (a.min_hotspots, a.cutoff))
    if not hotspots:
        print("  NOTE: no hotspots given, so nothing is rejected on contact. This stage then only "
              "reports distances and copies everything through.")

    if span:
        print("  target span:  %d-%d (the numbering the hotspots are written in)" % span)
    rows = [judge(p, hotspots, anchors, a.target_chain, a.binder_chain, a.cutoff, a.min_hotspots,
                  span) for p in files]
    for line in dict.fromkeys(r["note"] for r in rows if r["note"]):
        print("  " + line)

    kept = [r for r in rows if r["keep"]]
    if a.max_keep > 0 and len(kept) > a.max_keep:
        kept.sort(key=lambda r: float(r["min_dist"]) if r["min_dist"] else float("inf"))
        for r in kept[a.max_keep:]:
            r["keep"] = False
            r["why"] = "outside the best %d by hotspot distance" % a.max_keep
        kept = kept[:a.max_keep]

    for r in kept:
        shutil.copy2(r["path"], str(keep_dir / Path(r["path"]).name))
    summary = write_report(rows, out, {"stage": "filter_backbones", "cutoff": a.cutoff,
                                       "min_hotspots": a.min_hotspots,
                                       "hotspots": ["%s%d" % h for h in hotspots],
                                       "target_span": ("%d-%d" % span) if span else "",
                                       "keep_dir": str(keep_dir)})
    print("\n  kept %d of %d -> %s" % (summary["kept"], summary["total"], keep_dir))
    for r in rows:
        if not r["keep"]:
            print("  [drop] %-40s %s" % (r["file"], r["why"]))
    # A hotspot that is not in the structure is not a binder that missed, so this is not a result:
    # it is a question asked in the wrong numbering. Reporting it as 0 of 0 contacts, which is what
    # this did before, loses one real backbone and reads like the design's fault.
    if hotspots and rows and not any(r["present"] for r in rows):
        seen = sorted({r["target_range"] for r in rows if r["target_range"]})
        sys.stdout.flush()        # one log file, two streams: without this the error lands first
        print("ERROR: none of the hotspots exists in these structures, so nothing could be "
              "measured and no backbone was judged.", file=sys.stderr)
        print("  hotspots given:   %s" % ", ".join("%s%d" % h for h in hotspots), file=sys.stderr)
        print("  chain %s here:     %s" % (a.target_chain, " / ".join(seen) or "no residues"),
              file=sys.stderr)
        if span:
            print("  --target-span %d-%d was given but did not map them, so the chain length does "
                  "not match the span. Check that the span is the one the generator was pointed at."
                  % span, file=sys.stderr)
        else:
            print("  what to do:       pass --target-span LO-HI, the range of the target the "
                  "generator was pointed at. The hotspots are then mapped onto this chain by "
                  "position. RFD3 renumbers the target it hands back, so the numbering of your "
                  "target file does not survive it.", file=sys.stderr)
        return 1
    if not summary["kept"]:
        sys.stdout.flush()
        _empty(a.fail_if_empty,
               "no backbone passed, so there is nothing to design sequences for"
               if a.fail_if_empty else "no backbone passed")
        near = [float(r["min_dist"]) for r in rows if r["min_dist"]]
        if near:
            # The hotspots were found and measured, so this is a real miss and the numbering is the
            # one thing not to go looking at. How close the best one got is what decides whether to
            # raise the sampling or the cutoff, and working it out by hand from report.tsv is a
            # step this can simply do.
            print("  closest any of them came: %.2f A against a %.1f A cutoff, over %d backbone(s). "
                  "A de novo backbone either lands on the patch or does not, so the usual answer is "
                  "more samples rather than a looser gate." % (min(near), a.cutoff, len(rows)),
                  file=sys.stderr)
        else:
            print("  nothing was measurable, so check the chain letters and the hotspots first.",
                  file=sys.stderr)
        return 1 if a.fail_if_empty else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

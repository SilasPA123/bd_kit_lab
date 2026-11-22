#!/usr/bin/env python3
"""Choose which ProteinMPNN sequences are worth folding. Runs as its own cluster job.

Two filters from pipeline_opt_v2, in one stage, because they both read the same FASTA directory:

1. **best per backbone** (opt_v2's stage 2.6). ProteinMPNN writes N sampled sequences per backbone;
   folding all of them spends the whole prediction budget on whichever backbone happened to be
   sampled most. Keeping the best `--best-per-backbone` by `global_score` (lower is better) spends
   it on backbones instead. `--best-per-backbone 0` keeps all of them.
2. **composition** (opt_v2's low-alanine filter, and the `mpnn_max_ala_pct` gate ported into
   pipeline_bdark's MPNN redesign). A single amino acid over `--max-aa-pct` of the sequence is the
   failure mode this lab has actually hit: the baseline was 47 to 51 percent alanine, and the cause
   was ProteinMPNN's fixed-position heuristic, not the sampling temperature. `bias_aa` against
   alanine moved it by less than one point, so this is a filter, not a knob on the generator.

The output is a FASTA directory in exactly ProteinMPNN's own layout, one file per backbone, so the
stage after it needs no new code path: it is fed the same way a real ProteinMPNN run feeds it.

RECORD 0 IS NOT A DESIGN and that matters here more than anywhere else. ProteinMPNN writes the
backbone's own sequence first, with no `sample=` in its header, and every input builder in this lab
(`plain/inputs.py` here, `generate_af3_inputs_opt.py` in opt_v2) drops record 0 unconditionally. So
this writes a record 0 back: the native when there was one, otherwise the best design duplicated.
Writing only the kept designs would silently lose the first one of every file.

    python3 filter_seqs.py --in-dir <prev>/out/seqs --out-dir <run>/out \\
        --best-per-backbone 1 --max-aa-pct 40 --aa A

Stdlib only.
"""
import argparse
import json
import re
import sys
from pathlib import Path

GLOBAL_SCORE = re.compile(r"global_score\s*=\s*([-\d.eE+]+)")
SAMPLE = re.compile(r"sample\s*=\s*\d+")
PATTERNS = ("*.fa", "*.fasta", "*.fas")


def read_fasta(path):
    """[(header without '>', sequence)] in file order."""
    out, head, seq = [], None, []
    with open(str(path), "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if line.startswith(">"):
                if head is not None:
                    out.append((head, "".join(seq)))
                head, seq = line[1:], []
            elif line.strip():
                seq.append(line.strip())
    if head is not None:
        out.append((head, "".join(seq)))
    return out


def score_of(header):
    """`global_score` from a ProteinMPNN header, or +inf when it is absent.

    +inf rather than 0.0 on purpose: a header with no score must sort LAST, not first. A missing
    score that ranked best is how a malformed file takes over a shortlist.
    """
    m = GLOBAL_SCORE.search(header)
    if not m:
        return float("inf")
    try:
        return float(m.group(1))
    except ValueError:
        return float("inf")


def aa_pct(seq, aa):
    """Percentage of `seq` that is `aa`, counting the designed chains only (the `/` is a break)."""
    body = seq.replace("/", "").replace(":", "").upper()
    return (100.0 * body.count(aa.upper()) / len(body)) if body else 0.0


def judge_file(path, aa, max_aa_pct, best_n, min_len, max_len):
    """(record rows, kept designs, native record) for one backbone FASTA."""
    recs = read_fasta(path)
    designs = [(h, s) for h, s in recs if SAMPLE.search(h)]
    if not designs and len(recs) > 1:
        # No `sample=` tags at all: fall back to the positional convention (record 0 is the input),
        # the same fallback opt_v2's select_best_seq_opt.py uses.
        designs = recs[1:]
    native = next(((h, s) for h, s in recs if not SAMPLE.search(h)), None)

    rows, scored = [], []
    for i, (head, seq) in enumerate(designs):
        body = seq.replace("/", "").replace(":", "")
        row = {"file": Path(path).name, "design": i + 1, "name": head.split(",")[0].strip(),
               "length": len(body), "global_score": score_of(head),
               "aa_pct": round(aa_pct(seq, aa), 2), "keep": False, "why": ""}
        if max_aa_pct > 0 and row["aa_pct"] > max_aa_pct:
            row["why"] = "%.1f%% %s, over the %.1f%% limit" % (row["aa_pct"], aa.upper(), max_aa_pct)
        elif min_len and row["length"] < min_len:
            row["why"] = "%d residues, under %d" % (row["length"], min_len)
        elif max_len and row["length"] > max_len:
            row["why"] = "%d residues, over %d" % (row["length"], max_len)
        else:
            scored.append((row, head, seq))
        rows.append(row)

    scored.sort(key=lambda t: t[0]["global_score"])
    if best_n > 0 and len(scored) > best_n:
        for row, _h, _s in scored[best_n:]:
            row["why"] = "not in the best %d by global_score for this backbone" % best_n
        scored = scored[:best_n]
    for row, _h, _s in scored:
        row["keep"] = True
    return rows, [(h, s) for _r, h, s in scored], native


COLUMNS = ("file", "design", "name", "keep", "why", "global_score", "aa_pct", "length")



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
    ap = argparse.ArgumentParser(description="Pick which MPNN sequences go on to be folded.")
    ap.add_argument("--in-dir", required=True, help="ProteinMPNN seqs directory")
    ap.add_argument("--out-dir", required=True, help="this stage's out directory")
    ap.add_argument("--best-per-backbone", type=int, default=1,
                    help="keep this many best-global_score designs per backbone (0 = all)")
    ap.add_argument("--max-aa-pct", type=float, default=40.0,
                    help="reject a design with more than this %% of one residue type (0 = off)")
    ap.add_argument("--aa", default="A", help="which residue that limit is about (default A)")
    ap.add_argument("--min-len", type=int, default=0)
    ap.add_argument("--fail-if-empty", action="store_true",
                    help="exit non-zero when nothing passes. The chain sets this when a "
                         "later stage depends on this one; on its own, a filter that found "
                         "nothing reports that and exits 0")
    ap.add_argument("--max-len", type=int, default=0)
    ap.add_argument("--max-total", type=int, default=0,
                    help="overall cap, best global_score first (0 = no cap)")
    a = ap.parse_args()

    files = []
    for pat in PATTERNS:
        files += sorted(Path(a.in_dir).rglob(pat))
    files = sorted(set(p for p in files if p.is_file()))
    if not files:
        print("ERROR: no FASTA files under %s" % a.in_dir, file=sys.stderr)
        return 1

    out = Path(a.out_dir)
    seq_dir = out / "seqs"
    seq_dir.mkdir(parents=True, exist_ok=True)

    print("  backbones:    %d FASTA files" % len(files))
    print("  per backbone: %s" % ("all designs" if a.best_per_backbone <= 0
                                  else "best %d by global_score" % a.best_per_backbone))
    print("  composition:  %s" % ("off" if a.max_aa_pct <= 0
                                  else "at most %.1f%% %s" % (a.max_aa_pct, a.aa.upper())))

    rows, keep = [], []
    for p in files:
        frows, designs, native = judge_file(p, a.aa, a.max_aa_pct, a.best_per_backbone,
                                            a.min_len, a.max_len)
        rows += frows
        if designs:
            keep.append((p, designs, native))

    if a.max_total > 0:
        flat = sorted(((score_of(h), p, h, s) for p, ds, _n in keep for h, s in ds),
                      key=lambda t: t[0])[:a.max_total]
        allowed = set((str(p), h) for _sc, p, h, _s in flat)
        trimmed = []
        for p, designs, native in keep:
            left = [(h, s) for h, s in designs if (str(p), h) in allowed]
            if left:
                trimmed.append((p, left, native))
        for r in rows:
            if r["keep"] and not any(r["name"] in h for _p, ds, _n in trimmed for h, _s in ds):
                r["keep"], r["why"] = False, "outside the overall best %d" % a.max_total
        keep = trimmed

    written = 0
    for p, designs, native in keep:
        head0, seq0 = native if native else designs[0]
        lines = [">%s" % head0, seq0]
        for h, s in designs:
            lines += [">%s" % h, s]
        (seq_dir / p.name).write_text("\n".join(lines) + "\n", newline="\n")
        written += len(designs)

    with open(str(out / "report.tsv"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\t".join(COLUMNS) + "\n")
        for r in rows:
            val = r.get("global_score")
            r = dict(r, global_score=("" if val == float("inf") else "%.4f" % val))
            fh.write("\t".join(str(r.get(c, "")) for c in COLUMNS) + "\n")
    summary = {"stage": "filter_seqs", "total": len(rows), "kept": written,
               "dropped": len(rows) - written, "backbones_in": len(files),
               "backbones_out": len(keep), "best_per_backbone": a.best_per_backbone,
               "max_aa_pct": a.max_aa_pct, "aa": a.aa.upper(), "seq_dir": str(seq_dir)}
    (out / "summary.json").write_text(json.dumps(summary, indent=2), newline="\n")

    print("\n  kept %d of %d designs, on %d of %d backbones -> %s"
          % (written, len(rows), len(keep), len(files), seq_dir))
    if not written:
        _empty(a.fail_if_empty,
               "every sequence was rejected, so there is nothing to fold" if a.fail_if_empty
               else "every sequence was rejected",
               "raise --max-aa-pct, or check that ProteinMPNN wrote global_score in its headers")
        return 1 if a.fail_if_empty else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

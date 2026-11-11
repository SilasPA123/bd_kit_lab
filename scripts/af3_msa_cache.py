#!/usr/bin/env python3
"""Compute an AlphaFold3 target MSA once, then embed it into every input JSON.

Without this, AF3 runs its data pipeline (jackhmmer) per design, recomputing the identical MSA for
the same target chain once per prediction. For a 194-residue target that is tens of minutes each,
and it is the reason the first AF3 batch was 12 designs instead of 56.

Two steps:

  `make-input`  writes a single AF3 JSON holding only the target chain. Run AF3 on it normally
                (with its data pipeline) to produce `<name>_data.json`, which carries the computed
                unpairedMsa / pairedMsa / templates.

  `embed`       reads that `_data.json`, pulls out the MSA fields for the target chain, and writes
                them into every design JSON under a directory. Designed chains get explicit EMPTY
                MSA fields, which is what tells AF3 they are de novo and have no homologues.

After `embed`, AF3 must be run with `--norun_data_pipeline` (the adapter's `no_msa=true`), or it
will ignore the embedded fields and recompute anyway.

The target chain is matched BY SEQUENCE, not by chain id, because the cache is reusable across runs
whose chain lettering may differ.
"""
import argparse
import json
import sys
from pathlib import Path

MSA_KEYS = ("unpairedMsa", "pairedMsa", "unpairedMsaPath", "pairedMsaPath", "templates")


def cmd_make_input(a):
    seq = Path(a.target_seq_file).read_text().strip().replace("\n", "")
    doc = {
        "name": a.name,
        "modelSeeds": [1],
        "sequences": [{"protein": {"id": a.chain, "sequence": seq}}],
        "dialect": "alphafold3",
        "version": 3,
    }
    out = Path(a.out); out.parent.mkdir(parents=True, exist_ok=True)
    open(out, "w", encoding="utf-8", newline="\n").write(json.dumps(doc, indent=2))  # py3.9 safe
    print(f"wrote {out} ({len(seq)} aa, chain {a.chain})")
    print("Now run AF3 on it WITH its data pipeline, then use `embed` on the *_data.json it writes.")


def _find_target(doc, seq):
    for e in doc.get("sequences", []):
        p = e.get("protein")
        if p and p.get("sequence", "").replace("\n", "") == seq:
            return p
    return None


def cmd_embed(a):
    seq = Path(a.target_seq_file).read_text().strip().replace("\n", "")
    data = json.loads(Path(a.data_json).read_text())
    src = _find_target(data, seq)
    if src is None:
        got = [(e.get("protein") or {}).get("id") for e in data.get("sequences", [])]
        sys.exit(f"target sequence not found in {a.data_json} (chains present: {got})")

    cache = {k: src[k] for k in MSA_KEYS if k in src}
    if not any(k in cache for k in ("unpairedMsa", "pairedMsa", "unpairedMsaPath", "pairedMsaPath")):
        sys.exit(f"{a.data_json} has no MSA fields for the target - was AF3 run WITH its data "
                 f"pipeline? keys found: {sorted(src)}")
    n_msa = cache.get("unpairedMsa", "").count(">")
    print(f"cached fields: {sorted(cache)}  (unpairedMsa has ~{n_msa} sequences)")

    files = sorted(Path(a.inputs).rglob("*.json"))
    if not files:
        sys.exit(f"no JSONs under {a.inputs}")
    done = miss = 0
    for f in files:
        try:
            doc = json.loads(f.read_text())
        except json.JSONDecodeError:
            miss += 1; continue
        tgt = _find_target(doc, seq)
        if tgt is None:
            miss += 1; continue
        tgt.update(cache)
        for e in doc.get("sequences", []):          # designed chains: explicit empty MSA
            p = e.get("protein")
            if p is not None and p is not tgt:
                p.setdefault("unpairedMsa", "")
                p.setdefault("pairedMsa", "")
                p.setdefault("templates", [])
        open(f, "w", encoding="utf-8", newline="\n").write(json.dumps(doc, indent=2))  # py3.9 safe
        done += 1
    print(f"embedded into {done} JSON(s); {miss} skipped (target sequence not present)")
    print("Run AF3 with --norun_data_pipeline (adapter: -p no_msa=true) or this is wasted.")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("make-input")
    p.add_argument("--target-seq-file", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--chain", default="A")
    p.add_argument("--name", default="target_msa")
    p.set_defaults(fn=cmd_make_input)
    p = sub.add_parser("embed")
    p.add_argument("--data-json", required=True, help="AF3's <name>_data.json from the MSA run")
    p.add_argument("--target-seq-file", required=True)
    p.add_argument("--inputs", required=True, help="directory of design JSONs, searched recursively")
    p.set_defaults(fn=cmd_embed)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()

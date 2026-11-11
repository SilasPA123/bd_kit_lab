#!/usr/bin/env python3
"""Write an RFD4-Proteina binder condition spec (YAML) from a target structure.

Stdlib only, so it runs on the login node, inside a job, or locally for a dry run. It encodes the
repository default for protein binders (docs/how-to/binder-in-10-lines.md): target backbone-only
internal geometry (C_CRDGRP), full target sequence (C_SEQ) and the requested hotspots (C_HOT).

    python rfd4_make_spec.py --target t.pdb --chain A --residues 17-131 \
        --hotspots A56,A115,A123 --binder-len 50-120 --out binder.yaml

Residue numbers in `contig` and in selections resolve against the ORIGINAL numbering of the input
(the mmCIF label_seq_id; for a PDB, its residue numbers). Hotspots select the side chain of each
residue (C_HOT is atom level); Gly, or a residue name that cannot be read, selects the whole residue.
"""
import argparse
import re
import sys
from pathlib import Path


def pdb_residues(path, chain):
    """{resnum: resname} for one chain of a PDB file; empty if the file is not a PDB."""
    out = {}
    for ln in Path(path).read_text().splitlines():
        if ln.startswith(("ATOM", "HETATM")) and len(ln) > 26 and ln[21] == chain:
            try:
                out.setdefault(int(ln[22:26]), ln[17:20].strip())
            except ValueError:
                pass
    return out


def pdb_segments(path, chain):
    """Contiguous residue runs of a chain: split at numbering gaps and at C(i)-N(i+1) > 2.0 A."""
    import math
    res = {}
    for ln in Path(path).read_text().splitlines():
        if ln.startswith("ATOM") and len(ln) > 54 and ln[21] == chain:
            xyz = (float(ln[30:38]), float(ln[38:46]), float(ln[46:54]))
            res.setdefault(int(ln[22:26]), {})[ln[12:16].strip()] = xyz
    ns = sorted(res)
    segs, cur = [], ns[:1]
    for a, b in zip(ns, ns[1:]):
        c, n = res[a].get("C"), res[b].get("N")
        if b != a + 1 or (c and n and math.dist(c, n) > 2.0):
            segs.append(cur)
            cur = []
        cur.append(b)
    if cur:
        segs.append(cur)
    return segs


def pdb_to_cif(pdb_path, cif_path, chain=None, relabel=None):
    """Convert a PDB to mmCIF with biotite (condition specs reject .pdb). Residue numbers are kept
    (label_seq_id = auth_seq_id = the PDB residue number), so contig and hotspot numbers still apply."""
    import biotite.structure.io.pdb as pdbio
    import biotite.structure.io.pdbx as pdbx
    arr = pdbio.PDBFile.read(str(pdb_path)).get_structure(model=1, include_bonds=True)
    if relabel:
        # one chain per continuous run: RFD4 rejects a bond between residues that are far apart
        ids = arr.chain_id.astype(object)
        for i, (c, r) in enumerate(zip(arr.chain_id, arr.res_id)):
            if c == chain and int(r) in relabel:
                ids[i] = relabel[int(r)]
        arr.chain_id = ids.astype(arr.chain_id.dtype)
    cif = pdbx.CIFFile()
    pdbx.set_structure(cif, arr, data_block="target")
    cif.write(str(cif_path))
    return arr


def parse_hotspots(text):
    hs = []
    for tok in re.split(r"[,\s\[\]]+", text or ""):
        if tok:
            m = re.fullmatch(r"([A-Za-z])(\d+)", tok)
            if not m:
                raise SystemExit("bad hotspot %r (expected like A56)" % tok)
            hs.append((m.group(1), int(m.group(2))))
    return hs


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--target", required=True, help="target structure (PDB or CIF); a PDB is converted to CIF next to --out")
    ap.add_argument("--chain", default="A")
    ap.add_argument("--residues", help="target residue range, e.g. 17-131 (default: whole chain, PDB only)")
    ap.add_argument("--target-contig", help="raw target contig tokens, e.g. 'A17-60,A70-131' (overrides --residues)")
    ap.add_argument("--hotspots", default="", help="e.g. A56,A115,A123")
    ap.add_argument("--binder-len", default="50-120", help="binder length range, e.g. 50-120")
    ap.add_argument("--name", default="binder")
    ap.add_argument("--hotspot-atoms", choices=["sidechain", "residue"], default="sidechain")
    ap.add_argument("--split-breaks", action="store_true",
                    help="keep EVERY run longer than --min-seg as its own chain (instead of the longest run only)")
    ap.add_argument("--min-seg", type=int, default=10)
    ap.add_argument("--no-seq", action="store_true", help="do not provide the target sequence (C_SEQ)")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    is_pdb = a.target.lower().endswith((".pdb", ".ent"))
    names = pdb_residues(a.target, a.chain) if is_pdb else {}
    target_in, relabel, chain_of = a.target, None, {}
    tchains = [a.chain]
    if a.split_breaks and a.target_contig:
        raise SystemExit("--split-breaks builds the contig itself; drop --target-contig")
    if a.split_breaks and not is_pdb:
        raise SystemExit("--split-breaks needs a PDB target")
    if a.target_contig:
        tcontig = a.target_contig
    elif a.split_breaks:
        segs = [x for x in pdb_segments(a.target, a.chain) if len(x) >= a.min_seg]
        spare = [c for c in "STUVWXYZQPONMLKJIHGFED" if c != a.chain]
        toks = []
        relabel = {}
        for i, seg in enumerate(segs):
            ch = a.chain if i == 0 else spare[i - 1]
            tchains.append(ch) if i else None
            for n in seg:
                relabel[n] = ch
                chain_of[n] = ch
            toks.append("%s%d-%d" % (ch, seg[0], seg[-1]))
        tcontig = ", /0, ".join(toks)
        print("split into %d chains: %s" % (len(segs), toks), file=sys.stderr)
    else:
        if a.residues:
            lo, hi = a.residues.split("-")
        elif names:
            segs = pdb_segments(a.target, a.chain)
            best = max(segs, key=len)
            lo, hi = best[0], best[-1]
            if len(segs) > 1:
                print("WARNING: chain %s has %d breaks, using the longest run %s-%s of %s; "
                      "pass --target-contig or --split-breaks" % (a.chain, len(segs) - 1, lo, hi,
                                                                  [(x[0], x[-1]) for x in segs]), file=sys.stderr)
        else:
            raise SystemExit("give --residues or --target-contig (cannot infer the range from a non-PDB target)")
        tcontig = "%s%s-%s" % (a.chain, lo, hi)
    if is_pdb:
        target_in = str(Path(a.out).with_name(Path(a.target).stem + ".cif"))
        pdb_to_cif(a.target, target_in, a.chain, relabel)
        print("converted %s -> %s" % (a.target, target_in))
    contig = "%s, /0, %s" % (a.binder_len, tcontig.replace(",", ", ").replace(",  ", ", "))

    lines = [
        "%s:" % a.name,
        "  input: %s" % Path(target_in).as_posix(),
        '  contig: "%s"' % contig,
        "  conditions:",
        "    C_CRDGRP: {1: [%s]}" % ", ".join(
            "{select: \"sel('%s/*/*/[N,CA,C,O]')\"}" % c for c in tchains),
    ]
    if not a.no_seq:
        lines.append("    C_SEQ: {true: [%s]}" % ", ".join("{select: \"sel('%s')\"}" % c for c in tchains))
    hs = parse_hotspots(a.hotspots)
    if hs:
        sels = []
        for ch, n in hs:
            on_target = ch == a.chain  # residue numbers refer to the original chain
            if chain_of and on_target:
                ch = chain_of.get(n, ch)  # the residue lives on a relabelled run
            gly = names.get(n) == "GLY" if on_target else False
            if a.hotspot_atoms == "sidechain" and names and not gly and on_target:
                sels.append("{select: \"sel('%s/*/%d') and not is_protein_backbone\"}" % (ch, n))
            else:
                sels.append("{select: \"sel('%s/*/%d')\"}" % (ch, n))
        lines.append("    C_HOT: {true: [%s]}" % ", ".join(sels))
    Path(a.out).write_text("\n".join(lines) + "\n")
    print("wrote %s (%d hotspots, contig %s)" % (a.out, len(hs), contig))
    return 0


if __name__ == "__main__":
    sys.exit(main())

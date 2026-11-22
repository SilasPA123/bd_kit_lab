#!/usr/bin/env python3
"""Normalise diffusion output (mmCIF, plain or gzipped) into ProteinMPNN-ready PDB.

RFD3 writes gzipped mmCIF and RFD4 writes mmCIF; ProteinMPNN reads PDB. Without this step neither
generator can feed a sequence design step at all, which is why it is the first link in every chain
that starts from one of them.

Two things it has to get right, both learned from the rfd1 output it has to match:
  * the DESIGNED chain must be B and the TARGET chain A, because that is what rfd1 produces and what
    the rest of a funnel (`-p chains=B`) assumes;
  * residues are renumbered from 1 for the binder, while the target keeps the numbering IT CAME
    WITH, again matching rfd1.

That second point is not the same as keeping the numbering of the target FILE, and the difference
cost a live chain (2026-11-20). RFD3's own mmCIF carries auth_seq_id 1..N for the target whatever
range the contig asked for, so this script faithfully writes 1..N and the original numbering is
already gone upstream of here: it cannot be recovered from what RFD3 hands over. Hotspots written
in the target file's numbering therefore do NOT apply to these files. `filter_backbones` takes
`--target-span` for exactly this and maps them by position.

Which generators do it, checked on real output 2026-11-22 rather than assumed: rfd1 PRESERVES the
numbering (contig A189-383 in, chain A 189-383 out), rfd3 and rfd4 both renumber from 1 (rfd4 does
it on every chain). So the mapping matters for two of the three, and rfd1 falls through it as the
identity, which is why it is a position mapping and not a per-tool offset.

Chain roles are decided by SIZE, not by the letter the generator happened to use. `--target-len`
makes that explicit, and with it the script refuses a file whose largest chain is the wrong size
rather than quietly designing the target instead of the binder.

    python3 rfd3_to_pdb.py --in-dir <out> --out-dir <pdb dir> [--target-len 194] [--pattern '*.cif.gz,*.cif']

Taken from `egfr/scripts/rfd3_to_pdb.py` in the toolbox this kit was split from, where it normalised
450 RFD3 backbones into the EGFR funnel. Changes here: several glob patterns, `--target-len` is
optional (without it the larger chain is the target), and a non-zero exit when nothing converted.
Stdlib only, because it runs inside a job on a node with no environment of its own.
"""
import argparse
import sys
from pathlib import Path

try:
    # One atom parser for every cluster-side script, in scripts/_structio.py. `filter_backbones.py`
    # measures hotspot contacts on exactly the files this writes, so a second copy of the rules
    # about what counts as a residue would be two chances to disagree about the same file.
    from _structio import read_cif_atoms
except ImportError:                                  # imported as a module rather than run
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _structio import read_cif_atoms


def write_pdb(atoms, path, chain_map, renumber_from_one):
    """chain_map: old chain id -> new chain id. renumber_from_one: the NEW ids to renumber."""
    lines, serial = [], 1
    order, seen = [], set()
    for a in atoms:
        c = chain_map[a["chain"]]
        if c not in seen:
            seen.add(c)
            order.append(c)
    for c in sorted(order):                      # A (target) before B (binder)
        sub = [a for a in atoms if chain_map[a["chain"]] == c]
        if not sub:
            continue
        resmap, nxt, rn, a = {}, 1, 0, None
        for a in sub:
            if c in renumber_from_one:
                if a["seq"] not in resmap:
                    resmap[a["seq"]] = nxt
                    nxt += 1
                rn = resmap[a["seq"]]
            else:
                rn = a["seq"]
            nm = a["name"]
            nm4 = (" " + nm).ljust(4) if len(nm) < 4 else nm
            lines.append("ATOM  %5d %s%4s %s%4d    %8.3f%8.3f%8.3f  1.00  0.00          %2s"
                         % (serial, nm4, a["comp"], c, rn, a["x"], a["y"], a["z"],
                            a["elem"] or nm[0]))
            serial += 1
        lines.append("TER   %5d      %4s %s%4d" % (serial, a["comp"], c, rn))
        serial += 1
    lines.append("END")
    Path(path).write_text("\n".join(lines) + "\n", newline="\n")


def convert_dir(in_dir, out_dir, target_len=None, tolerance=5, patterns=("*.cif.gz", "*.cif"),
                prefix="RFD", log=None):
    """Returns (converted, skipped). Writes <out_dir>/<prefix>_<n>.pdb, numbered from 0."""
    say = log or (lambda m: print(m, file=sys.stderr))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    files = []
    for pat in patterns:
        files += sorted(Path(in_dir).glob(pat))
    files = sorted(set(files))
    ok = skipped = 0
    for n, f in enumerate(files):
        atoms = read_cif_atoms(f)
        if not atoms:
            say("  SKIP %s: no atoms read" % f.name)
            skipped += 1
            continue
        chains = {}
        for at in atoms:
            chains.setdefault(at["chain"], set()).add(at["seq"])
        sizes = {c: len(v) for c, v in chains.items()}
        if len(sizes) != 2:
            say("  SKIP %s: expected 2 chains, found %s" % (f.name, sizes))
            skipped += 1
            continue
        tgt = max(sizes, key=lambda c: sizes[c])
        bnd = min(sizes, key=lambda c: sizes[c])
        if tgt == bnd:
            say("  SKIP %s: the two chains are the same size, so which is the binder is a guess" % f.name)
            skipped += 1
            continue
        if target_len and abs(sizes[tgt] - target_len) > tolerance:
            say("  SKIP %s: largest chain is %d residues, expected about %d"
                % (f.name, sizes[tgt], target_len))
            skipped += 1
            continue
        write_pdb(atoms, out / ("%s_%d.pdb" % (prefix, n)), {tgt: "A", bnd: "B"},
                  renumber_from_one={"B"})
        ok += 1
    return ok, skipped


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--in-dir", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--target-len", type=int, default=None,
                    help="residue count of the target chain; without it the larger chain is the target")
    ap.add_argument("--tolerance", type=int, default=5)
    ap.add_argument("--pattern", default="*.cif.gz,*.cif",
                    help="comma-separated globs, searched in order")
    ap.add_argument("--prefix", default="RFD")
    a = ap.parse_args()
    pats = tuple(p.strip() for p in a.pattern.split(",") if p.strip())
    ok, skipped = convert_dir(a.in_dir, a.out_dir, a.target_len, a.tolerance, pats, a.prefix)
    print("converted %d, skipped %d -> %s" % (ok, skipped, a.out_dir))
    if ok == 0:
        sys.exit("nothing converted from %s (patterns: %s)" % (a.in_dir, ", ".join(pats)))


if __name__ == "__main__":
    main()

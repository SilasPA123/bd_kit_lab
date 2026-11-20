#!/usr/bin/env python3
"""Normalise diffusion output (mmCIF, plain or gzipped) into ProteinMPNN-ready PDB.

RFD3 writes gzipped mmCIF and RFD4 writes mmCIF; ProteinMPNN reads PDB. Without this step neither
generator can feed a sequence design step at all, which is why it is the first link in every chain
that starts from one of them.

Two things it has to get right, both learned from the rfd1 output it has to match:
  * the DESIGNED chain must be B and the TARGET chain A, because that is what rfd1 produces and what
    the rest of a funnel (`-p chains=B`) assumes;
  * residues are renumbered from 1 for the binder, while the target keeps the numbering it came with,
    again matching rfd1. Hotspots are therefore still written in the target's own numbering later.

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
import gzip
import sys
from pathlib import Path

AA3 = {"ALA", "ARG", "ASN", "ASP", "CYS", "GLN", "GLU", "GLY", "HIS", "ILE", "LEU", "LYS",
       "MET", "PHE", "PRO", "SER", "THR", "TRP", "TYR", "VAL", "MSE"}


def read_cif_atoms(path):
    """Atom dicts from an mmCIF `_atom_site` loop. Model 1 only, standard residues only."""
    op = gzip.open if str(path).endswith(".gz") else open
    with op(path, "rt", errors="replace") as fh:
        lines = fh.read().splitlines()
    i, cols, rows = 0, None, []
    while i < len(lines):
        if lines[i].strip() == "loop_":
            j = i + 1
            if j < len(lines) and lines[j].startswith("_atom_site."):
                cols = []
                while j < len(lines) and lines[j].startswith("_atom_site."):
                    cols.append(lines[j].strip().split(".", 1)[1])
                    j += 1
                while j < len(lines):
                    s = lines[j].strip()
                    if not s or s.startswith(("#", "loop_", "_", "data_")):
                        break
                    rows.append(s.split())
                    j += 1
                break
            i = j
        i += 1
    if not cols:
        return []
    ix = {c: n for n, c in enumerate(cols)}

    def get(r, *names, **kw):
        for n in names:
            if n in ix and len(r) > ix[n]:
                return r[ix[n]]
        return kw.get("default", "")

    out = []
    for r in rows:
        if get(r, "group_PDB", default="ATOM") not in ("ATOM", "HETATM"):
            continue
        if get(r, "pdbx_PDB_model_num", default="1") not in ("1", ".", ""):
            continue
        comp = get(r, "label_comp_id", "auth_comp_id")
        if comp not in AA3:
            continue
        if get(r, "label_alt_id", default=".") not in (".", "?", "", "A"):
            continue
        try:
            out.append(dict(
                name=get(r, "label_atom_id", "auth_atom_id").strip('"'),
                comp="MET" if comp == "MSE" else comp,
                chain=get(r, "auth_asym_id", "label_asym_id"),
                seq=int(float(get(r, "auth_seq_id", "label_seq_id", default="0"))),
                x=float(get(r, "Cartn_x")), y=float(get(r, "Cartn_y")), z=float(get(r, "Cartn_z")),
                elem=get(r, "type_symbol", default=""),
            ))
        except (ValueError, TypeError):
            continue
    return out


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

"""Minimal structure I/O for the optimization module. Standard library only.

Reads PDB and mmCIF (heavy atoms, ATOM records), finds the binder residues that face the target,
and writes the normalised complex PDB that ProteinMPNN needs (every chain renumbered 1..n, so the
residue number IS the 1-based index ProteinMPNN uses in fixed_positions_jsonl).
"""
import math
import os

AA3 = {"ALA": "A", "ARG": "R", "ASN": "N", "ASP": "D", "CYS": "C", "GLN": "Q", "GLU": "E", "GLY": "G", "HIS": "H",
       "ILE": "I", "LEU": "L", "LYS": "K", "MET": "M", "PHE": "F", "PRO": "P", "SER": "S", "THR": "T", "TRP": "W",
       "TYR": "Y", "VAL": "V"}


class Residue:
    __slots__ = ("name", "num", "atoms")

    def __init__(self, name, num):
        self.name, self.num, self.atoms = name, num, []     # atoms: [(atom_name, element, x, y, z, bfactor)]


class Structure:
    def __init__(self):
        self.chains = {}                                    # chain id -> [Residue] in file order

    def sequence(self, chain):
        return "".join(AA3.get(r.name, "X") for r in self.chains[chain])


def _read_pdb(path):
    s = Structure()
    last = {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        lines = fh.read().splitlines()
    for l in lines:
        if not l.startswith("ATOM") or l[16] not in " A":
            continue
        el = l[76:78].strip() or l[12:16].strip()[0]
        if el == "H":
            continue
        ch, num, ic = l[21], int(l[22:26]), l[26]
        key = (ch, num, ic)
        if last.get(ch) != key:
            s.chains.setdefault(ch, []).append(Residue(l[17:20].strip(), num))
            last[ch] = key
        s.chains[ch][-1].atoms.append((l[12:16].strip(), el, float(l[30:38]), float(l[38:46]), float(l[46:54]), float(l[60:66] or 0)))
    return s


def _read_cif(path):
    s = Structure()
    cols = []
    last = {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        lines = fh.read().splitlines()
    for l in lines:
        if l.startswith("_atom_site."):
            cols.append(l.strip().split(".", 1)[1])
            continue
        if not l.startswith(("ATOM", "HETATM")) or not cols:
            continue
        t = l.split()
        if len(t) < len(cols):
            continue
        d = dict(zip(cols, t))
        if d.get("group_PDB") != "ATOM" or d.get("type_symbol") == "H":
            continue
        ch = d.get("label_asym_id") or d.get("auth_asym_id")
        num = int(d.get("label_seq_id") or d.get("auth_seq_id"))
        if last.get(ch) != num:
            s.chains.setdefault(ch, []).append(Residue(d["label_comp_id"], num))
            last[ch] = num
        s.chains[ch][-1].atoms.append((d["label_atom_id"].strip('"'), d.get("type_symbol", "C"), float(d["Cartn_x"]),
                                       float(d["Cartn_y"]), float(d["Cartn_z"]), float(d.get("B_iso_or_equiv", 0) or 0)))
    return s


def read_structure(path):
    p = str(path).lower()
    return _read_cif(path) if p.endswith((".cif", ".mmcif")) else _read_pdb(path)


def _cells(points, size):
    grid = {}
    for p in points:
        grid.setdefault((int(p[0] // size), int(p[1] // size), int(p[2] // size)), []).append(p)
    return grid


def _near(grid, p, size, cutoff):
    cx, cy, cz = int(p[0] // size), int(p[1] // size), int(p[2] // size)
    c2 = cutoff * cutoff
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for dz in (-1, 0, 1):
                for q in grid.get((cx + dx, cy + dy, cz + dz), ()):
                    if (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2 <= c2:
                        return True
    return False


def facing_positions(struct, binder_chain, target_chains, cutoff):
    """1-based indices (position in the binder chain) of residues with any heavy atom within cutoff of any target heavy atom."""
    tgt = [(a[2], a[3], a[4]) for c in target_chains for r in struct.chains[c] for a in r.atoms]
    grid = _cells(tgt, cutoff)
    out = []
    for i, r in enumerate(struct.chains[binder_chain], 1):
        if any(_near(grid, (a[2], a[3], a[4]), cutoff, cutoff) for a in r.atoms):
            out.append(i)
    return out


def write_complex_pdb(struct, chain_order, path):
    """Write the chains in chain_order, each renumbered 1..n, heavy atoms only. Returns {chain: n_residues}."""
    lines, n, sizes = [], 0, {}
    for ch in chain_order:
        for i, r in enumerate(struct.chains[ch], 1):
            for (name, el, x, y, z, b) in r.atoms:
                n += 1
                nm = (" " + name if len(name) < 4 else name).ljust(4)
                lines.append("ATOM  %5d %s %3s %s%4d    %8.3f%8.3f%8.3f  1.00%6.2f          %2s" % (n % 100000, nm, r.name, ch, i, x, y, z, b, el))
        sizes[ch] = len(struct.chains[ch])
        lines.append("TER")
    lines.append("END")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return sizes


def min_distance(struct, chain_a, chain_b):
    a = [(x[2], x[3], x[4]) for r in struct.chains[chain_a] for x in r.atoms]
    b = [(x[2], x[3], x[4]) for r in struct.chains[chain_b] for x in r.atoms]
    return min(math.dist(p, q) for p in a for q in b)

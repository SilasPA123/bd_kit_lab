#!/usr/bin/env python3
"""Structure reading for the cluster-side scripts: mmCIF loops, PDB columns, CA coordinates.

Why this exists as its own module. Three scripts in this directory need the same two things, and
getting either of them subtly wrong is the kind of mistake that does not raise: `rfd3_to_pdb.py`
normalises diffusion output, `filter_backbones.py` measures hotspot contacts on it, and
`_metrics.py` reads confidence loops out of predicted CIFs. One parser, one set of rules about what
counts as an atom, and one place to fix it.

The rules, all of them learned from files this lab has actually run:

- a PDB line is read BY COLUMN, never by splitting on whitespace. Chain id is column 22 and the
  residue number is 23 to 26, and a four-character atom name or a five-digit serial closes the gap
  that `split()` depends on. `awk '{print $5}'` on a PDB is the oldest silent bug in this field.
- mmCIF is read from the `_atom_site` loop, model 1 only, standard residues only, altloc blank or A.
- MSE is read as MET, because a selenomethionine in a target is still a methionine to a binder.
- a residue's position is its CA. For a contact that is a 6 angstrom question, not a 4 angstrom one,
  which is why `check_hotspot_contacts_opt.py` in pipeline_opt_v2 uses CA with a 6.0 cutoff and so
  does `filter_backbones.py` here.

Stdlib only: these run inside a job on a node with no environment of their own.
"""
import gzip
from pathlib import Path

AA3 = {"ALA", "ARG", "ASN", "ASP", "CYS", "GLN", "GLU", "GLY", "HIS", "ILE", "LEU", "LYS",
       "MET", "PHE", "PRO", "SER", "THR", "TRP", "TYR", "VAL", "MSE"}

THREE_TO_ONE = {
    "ALA": "A", "ARG": "R", "ASN": "N", "ASP": "D", "CYS": "C", "GLN": "Q", "GLU": "E",
    "GLY": "G", "HIS": "H", "ILE": "I", "LEU": "L", "LYS": "K", "MET": "M", "PHE": "F",
    "PRO": "P", "SER": "S", "THR": "T", "TRP": "W", "TYR": "Y", "VAL": "V", "MSE": "M",
}

#: Structure files these scripts will open, in the order a glob should prefer them.
PATTERNS = ("*.pdb", "*.cif", "*.cif.gz", "*.pdb.gz")


def _open(path):
    op = gzip.open if str(path).endswith(".gz") else open
    return op(str(path), "rt", errors="replace")


def parse_loop(path, prefix):
    """Rows of the first mmCIF `loop_` whose column names start with `prefix`.

    A row is {full column name: string value}. Used for `_atom_site` and for the `_ma_qa_metric*`
    confidence loops, which is why it is here and not inside the metrics module.

    Quoted values are kept whole. A confidence loop never has them, but `_atom_site.label_atom_id`
    does (`"CA"` happens), and a splitter that breaks on the quote shifts every later column by one.
    """
    rows, cols, state = [], [], "scan"
    with _open(path) as fh:
        for raw in fh:
            line = raw.strip()
            if state == "scan":
                if line == "loop_":
                    state, cols = "cols", []
                continue
            if state == "cols":
                if line.startswith(prefix + "."):
                    cols.append(line.split()[0])
                    continue
                if not cols:
                    state = "scan"                      # some other loop
                    if line == "loop_":
                        state, cols = "cols", []
                    continue
                state = "data"                          # fall through to the first data line
            if state == "data":
                if not line or line.startswith(("#", "loop_", "_", "data_")):
                    break
                vals = _split_cif(line)
                if len(vals) >= len(cols):
                    rows.append(dict(zip(cols, vals[:len(cols)])))
    return rows


def _split_cif(line):
    """Split one mmCIF data line, keeping quoted values whole."""
    out, cur, quote = [], [], None
    for ch in line:
        if quote:
            if ch == quote:
                quote = None
            else:
                cur.append(ch)
        elif ch in ("'", '"'):
            quote = ch
        elif ch.isspace():
            if cur:
                out.append("".join(cur))
                cur = []
        else:
            cur.append(ch)
    if cur:
        out.append("".join(cur))
    return out


def read_cif_atoms(path):
    """Atom dicts from an mmCIF `_atom_site` loop. Model 1 only, standard residues only."""
    out = []
    for r in parse_loop(path, "_atom_site"):
        def get(*names, **kw):
            for n in names:
                v = r.get("_atom_site." + n)
                if v is not None:
                    return v
            return kw.get("default", "")
        if get("group_PDB", default="ATOM") not in ("ATOM", "HETATM"):
            continue
        if get("pdbx_PDB_model_num", default="1") not in ("1", ".", ""):
            continue
        comp = get("label_comp_id", "auth_comp_id")
        if comp not in AA3:
            continue
        if get("label_alt_id", default=".") not in (".", "?", "", "A"):
            continue
        try:
            out.append(dict(
                name=get("label_atom_id", "auth_atom_id").strip('"'),
                comp="MET" if comp == "MSE" else comp,
                chain=get("auth_asym_id", "label_asym_id"),
                seq=int(float(get("auth_seq_id", "label_seq_id", default="0"))),
                x=float(get("Cartn_x")), y=float(get("Cartn_y")), z=float(get("Cartn_z")),
                elem=get("type_symbol", default=""),
            ))
        except (ValueError, TypeError):
            continue
    return out


def read_pdb_atoms(path):
    """Atom dicts from a PDB file, read by column. Model 1 only, standard residues only."""
    out = []
    with _open(path) as fh:
        for line in fh:
            if line.startswith("ENDMDL"):
                break
            if not line.startswith(("ATOM  ", "HETATM")):
                continue
            comp = line[17:20].strip()
            if comp not in AA3:
                continue
            if line[16] not in (" ", "A"):               # altloc
                continue
            try:
                out.append(dict(
                    name=line[12:16].strip(),
                    comp="MET" if comp == "MSE" else comp,
                    chain=line[21].strip() or "A",
                    seq=int(line[22:26]),
                    x=float(line[30:38]), y=float(line[38:46]), z=float(line[46:54]),
                    elem=line[76:78].strip(),
                ))
            except ValueError:
                continue
    return out


def read_atoms(path):
    """Atoms from a .pdb or .cif, gzipped or not, chosen by extension."""
    name = str(path).lower()
    if name.endswith((".cif", ".cif.gz", ".mmcif", ".mmcif.gz")):
        return read_cif_atoms(path)
    return read_pdb_atoms(path)


def ca_coords(atoms, chain=None):
    """{residue number: (x, y, z)} of the CA atoms, optionally of one chain only."""
    out = {}
    for a in atoms:
        if a["name"] != "CA":
            continue
        if chain is not None and a["chain"] != chain:
            continue
        out.setdefault(a["seq"], (a["x"], a["y"], a["z"]))
    return out


def chain_ids(atoms):
    """Chain ids in the order they first appear, which is the order the file lists them."""
    seen, out = set(), []
    for a in atoms:
        if a["chain"] not in seen:
            seen.add(a["chain"])
            out.append(a["chain"])
    return out


def chain_lengths(atoms):
    """{chain: number of residues with a CA}."""
    return {c: len(ca_coords(atoms, c)) for c in chain_ids(atoms)}


def sequence(atoms, chain):
    """One-letter sequence of a chain, in residue-number order."""
    seen = {}
    for a in atoms:
        if a["chain"] == chain and a["name"] == "CA":
            seen.setdefault(a["seq"], THREE_TO_ONE.get(a["comp"], "X"))
    return "".join(seen[k] for k in sorted(seen))


def dist(p, q):
    return ((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2) ** 0.5


def nearest(point, coords):
    """(residue number, distance) of the closest residue in `coords`, or (None, inf)."""
    best, bd = None, float("inf")
    for num, c in coords.items():
        d = dist(point, c)
        if d < bd:
            best, bd = num, d
    return best, bd


def find_structures(in_dir, patterns=PATTERNS, skip_seed_dirs=True):
    """Structure files under `in_dir`, recursively, sorted, deduplicated.

    `skip_seed_dirs` drops anything inside a `seed-*` directory. That is not cosmetic: AlphaFast and
    AF3 write the same prediction again inside `seed-N_sample-M/`, so a filter that counts files
    would count every design several times, and in pipeline_bdark a glob that reached into those
    directories would have re-admitted designs that an earlier stage had deliberately rejected.
    """
    root = Path(in_dir)
    hits = []
    for pat in patterns:
        for p in root.rglob(pat):
            if not p.is_file():
                continue
            if skip_seed_dirs and any(part.startswith("seed-") for part in p.relative_to(root).parts):
                continue
            hits.append(p)
    return sorted(set(hits))

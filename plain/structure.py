"""Read a structure so the GUI can draw it and let someone click the hotspots.

Two jobs, both read-only:

1. fetch the file. It is either on this machine (the path typed into a file field, before any upload)
   or already on the cluster, in which case it is read with `cat` through the same transport the rest
   of the API uses, so the read-only wrapper still applies and tests still never reach ssh.
2. parse out the residue list. The page needs to know which residues exist, in which chain and under
   which number, because a hotspot is written in the INPUT's own numbering (see the rfd4 notes in
   CLAUDE.md), not in any renumbered form. 3Dmol parses the same text again for the picture; this
   list is what the selection, the chain filter and the labels are built from.

PDB records are read by column, never by splitting on whitespace: residue numbers run into the chain
id in wide files, and an `awk $6` is exactly how that breaks. Only the first model is read.
"""
import os
import shlex

MAX_BYTES = 5_000_000
SUFFIXES = (".pdb", ".ent", ".cif", ".mmcif", ".pdb1")
_TOO_BIG = "__PLAIN_TOO_BIG__"
_NO_FILE = "__PLAIN_NO_FILE__"


class StructureError(Exception):
    """Something the person can act on: wrong suffix, missing file, too large."""

    def __init__(self, code, message, hint=""):
        Exception.__init__(self, message)
        self.code, self.message, self.hint = code, message, hint

    def to_dict(self):
        return {"code": self.code, "message": self.message, "hint": self.hint}


def _check_suffix(path, suffixes=None):
    allowed = suffixes or SUFFIXES
    if os.path.splitext(path)[1].lower() not in allowed:
        raise StructureError("bad_suffix", "not a file this reads: %r" % os.path.basename(path),
                             "expected one of " + ", ".join(allowed))


def fetch(path, prof=None, transport=None, suffixes=None):
    """Return (text, source). A local file wins; otherwise the path is read on the cluster.

    `suffixes` overrides what this will open, and defaults to structures. It exists so a config
    file can be loaded through THIS reader rather than a second one: one size limit, one set of
    refusals, one read-only cluster path. The caller says what it is reading, which is also what
    stops the viewer being handed a .json to draw.
    """
    path = (path or "").strip()
    if not path:
        raise StructureError("no_path", "no path given")
    _check_suffix(path, suffixes)
    if os.path.isfile(path):
        size = os.path.getsize(path)
        if size > MAX_BYTES:
            raise StructureError("too_big", "%s is %.1f MB; the viewer reads at most %.0f MB"
                                 % (os.path.basename(path), size / 1e6, MAX_BYTES / 1e6),
                                 "the run itself has no such limit, only this preview")
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(), "local"
    if not path.startswith("/"):
        raise StructureError("not_found", "no such file on this machine: %s" % path,
                             "give a full path, or a cluster path starting with /")
    if transport is None:
        raise StructureError("not_found", "no such file on this machine: %s" % path)
    q = shlex.quote(path)
    script = ('if [ ! -f %s ]; then echo %s; else\n'
              '  s=$(wc -c < %s); if [ "$s" -gt %d ]; then echo "%s $s"; else cat %s; fi\n'
              'fi\n') % (q, _NO_FILE, q, MAX_BYTES, _TOO_BIG, q)
    r = transport.run("bash -s", stdin=script)
    if r.returncode != 0:
        raise StructureError("cluster_unreachable", "could not read it on the cluster: %s"
                             % (r.stderr or r.stdout).strip()[:200],
                             "check ssh, then run `python launch.py doctor`")
    out = r.stdout
    if out.startswith(_NO_FILE):
        raise StructureError("not_found", "not on this machine and not on the cluster: %s" % path)
    if out.startswith(_TOO_BIG):
        mb = (out.split() + ["0"])[1]
        raise StructureError("too_big", "that file is %.1f MB; the viewer reads at most %.0f MB"
                             % (float(mb) / 1e6, MAX_BYTES / 1e6),
                             "the run itself has no such limit, only this preview")
    return out, "cluster"


def _pdb_residues(text):
    seen, ca_done, out = set(), set(), []
    for line in text.splitlines():
        if line.startswith("ENDMDL"):
            break
        if not (line.startswith("ATOM") or line.startswith("HETATM")):
            continue
        if len(line) < 54:
            continue
        alt = line[16]
        if alt not in (" ", "A"):                      # one conformer is enough to place a residue
            continue
        name = line[12:16].strip()
        chain = line[21].strip() or "_"
        seq = line[22:26].strip()
        icode = line[26].strip()
        key = (chain, seq, icode)
        try:
            xyz = [float(line[30:38]), float(line[38:46]), float(line[46:54])]
        except ValueError:
            continue
        if key in seen:
            # Prefer the CA for the label's position, but only the FIRST one: a second MODEL, or the
            # B conformer of an altLoc, would otherwise move the residue to its other copy.
            if name == "CA" and key not in ca_done:
                ca_done.add(key)
                for r in reversed(out):
                    if (r["chain"], str(r["seq"]), r["icode"]) == key:
                        r["xyz"] = xyz
                        break
            continue
        seen.add(key)
        if name == "CA":
            ca_done.add(key)
        out.append({"chain": chain, "seq": _int(seq), "icode": icode,
                    "name": line[17:20].strip(), "xyz": xyz,
                    "het": line.startswith("HETATM")})
    return out


def _int(s):
    try:
        return int(s)
    except ValueError:
        return s


def _cif_residues(text):
    lines, out, seen, ca_done = text.splitlines(), [], set(), set()
    i = 0
    while i < len(lines):
        if not lines[i].strip().startswith("_atom_site."):
            i += 1
            continue
        cols = {}
        while i < len(lines) and lines[i].strip().startswith("_atom_site."):
            cols[lines[i].strip().split(".", 1)[1].split()[0]] = len(cols)
            i += 1
        need = ("auth_asym_id" in cols or "label_asym_id" in cols) and "Cartn_x" in cols
        if not need:
            continue
        ch = cols.get("auth_asym_id", cols.get("label_asym_id"))
        sq = cols.get("auth_seq_id", cols.get("label_seq_id"))
        cm = cols.get("auth_comp_id", cols.get("label_comp_id"))
        at = cols.get("auth_atom_id", cols.get("label_atom_id"))
        ic = cols.get("pdbx_PDB_ins_code")
        md = cols.get("pdbx_PDB_model_num")
        grp = cols.get("group_PDB")
        x, y, z = cols["Cartn_x"], cols["Cartn_y"], cols["Cartn_z"]
        first_model = None
        while i < len(lines):
            raw = lines[i]
            s = raw.strip()
            i += 1
            if not s or s.startswith("#") or s.startswith("_") or s.startswith("loop_"):
                break
            try:
                f = shlex.split(s)
            except ValueError:
                continue
            if len(f) <= max(x, y, z):
                continue
            if md is not None:
                first_model = f[md] if first_model is None else first_model
                if f[md] != first_model:
                    break
            icode = "" if ic is None or f[ic] in ("?", ".") else f[ic]
            key = (f[ch], f[sq] if sq is not None else "", icode)
            try:
                xyz = [float(f[x]), float(f[y]), float(f[z])]
            except ValueError:
                continue
            is_ca = at is not None and f[at].strip('"') == "CA"
            if key in seen:
                if is_ca and key not in ca_done:
                    ca_done.add(key)
                    for r in reversed(out):
                        if (r["chain"], str(r["seq"]), r["icode"]) == key:
                            r["xyz"] = xyz
                            break
                continue
            seen.add(key)
            if is_ca:
                ca_done.add(key)
            out.append({"chain": f[ch], "seq": _int(f[sq]) if sq is not None else "",
                        "icode": icode, "name": f[cm] if cm is not None else "",
                        "xyz": xyz, "het": grp is not None and f[grp] == "HETATM"})
        if out:
            return out
    return out


def parse(text, fmt=None):
    """Residue list plus a per-chain summary. `fmt` is guessed from the content when not given."""
    if fmt is None:
        fmt = "cif" if ("_atom_site." in text or text.lstrip().startswith("data_")) else "pdb"
    residues = _cif_residues(text) if fmt == "cif" else _pdb_residues(text)
    chains, order = {}, []                    # kept in the order the file presents them
    for r in residues:
        c = chains.get(r["chain"])
        if c is None:
            c = chains[r["chain"]] = {"id": r["chain"], "n_residues": 0, "n_het": 0,
                                      "first": r["seq"], "last": r["seq"]}
            order.append(c)
        c["n_residues"] += 1
        c["n_het"] += 1 if r["het"] else 0
        c["last"] = r["seq"]
    return {"format": fmt, "residues": residues, "chains": order}


def read(path, prof=None, transport=None):
    text, source = fetch(path, prof, transport)
    fmt = "cif" if os.path.splitext(path)[1].lower() in (".cif", ".mmcif") else None
    out = parse(text, fmt)
    if not out["residues"]:
        raise StructureError("no_atoms", "no atoms found in %s" % os.path.basename(path),
                             "is it really a structure file?")
    out.update(path=path, source=source, text=text, n_residues=len(out["residues"]))
    return out

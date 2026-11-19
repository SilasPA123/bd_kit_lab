"""Read the numbers out of what a run produced. Stdlib only, local files only.

Step 6 of docs/GUI_SPEC.md. This parses what has already been downloaded into `outputs/<run_id>/`,
so it never touches the cluster and a wrong parser costs nothing but a re-read.

Scope on purpose: ProteinMPNN FASTA headers, AlphaFold3 / AlphaFast summary confidences and ranking
scores. Nothing here recomputes a score or re-folds anything; it reads what the tool wrote.

Histidine count is a column for every sequence, not a filter and not an option. The pH-selective
campaigns in this lab are built on interface histidines, and a table that makes you open a file to
count them is a table that gets ignored.
"""
import csv
import json
import os
import re

HEADER_KV = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([^,\s]+)")
NUMERIC = ("score", "global_score", "seq_recovery", "T", "iptm", "ptm", "ranking_score",
           "fraction_disordered", "has_clash", "plddt")


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def read_fasta(path):
    """[(header, sequence)] from a FASTA. Blank lines and comments are skipped, not guessed at."""
    out, head, seq = [], None, []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith((";", "#")):
                continue
            if line.startswith(">"):
                if head is not None:
                    out.append((head, "".join(seq)))
                head, seq = line[1:], []
            elif head is not None:
                seq.append(line)
    if head is not None:
        out.append((head, "".join(seq)))
    return out


def mpnn_rows(path):
    """One row per designed sequence in a ProteinMPNN FASTA.

    Record 0 is the INPUT sequence, not a design: it carries no `sample=` and is the backbone's own
    sequence. It is kept, flagged `input`, because seq_recovery is measured against it and dropping
    it silently is how a table ends up comparing designs with nothing.
    """
    rows = []
    for i, (head, seq) in enumerate(read_fasta(path)):
        kv = {k: v for k, v in HEADER_KV.findall(head)}
        row = {"file": os.path.basename(path), "record": i, "name": head.split(",")[0].strip(),
               "input": "sample" not in kv, "sequence": seq, "length": len(seq),
               "his": seq.upper().count("H"), "his_pct": round(100.0 * seq.upper().count("H") / len(seq), 2)
               if seq else 0.0}
        for k in NUMERIC:
            if k in kv:
                row[k] = _num(kv[k])
        rows.append(row)
    return rows


def af3_rows(path):
    """A row from an AF3 / AlphaFast `*_summary_confidences.json`.

    `iptm` is None for a single chain, which is a fact about the prediction and not a missing value,
    so it stays None rather than becoming 0 and ranking a monomer above a complex.
    """
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        try:
            d = json.load(fh)
        except ValueError:
            return []
    if not isinstance(d, dict):
        return []
    row = {"file": os.path.basename(path), "name": os.path.basename(path).split("_summary")[0]}
    for k in ("iptm", "ptm", "ranking_score", "fraction_disordered", "has_clash"):
        if k in d:
            row[k] = _num(d[k])
    chain = d.get("chain_iptm") or d.get("chain_ptm")
    if isinstance(chain, list) and chain:
        row["chain_iptm"] = [_num(x) for x in chain]
    return [row] if len(row) > 2 else []


def csv_rows(path):
    """A `*_ranking_scores.csv` or any small table the tool wrote, as rows with numbers converted."""
    rows = []
    with open(path, "r", encoding="utf-8", errors="replace", newline="") as fh:
        for rec in csv.DictReader(fh):
            row = {"file": os.path.basename(path)}
            for k, v in rec.items():
                if k:
                    row[k.strip()] = _num(v)
            rows.append(row)
    return rows[:2000]


def collect(root):
    """Walk a downloaded run folder and return {sequences, structures_scored, tables}.

    Unknown files are counted, never guessed at: a parser that tries everything reports numbers it
    invented on the one file whose format it did not know.
    """
    seqs, scored, tables, skipped = [], [], [], 0
    for base, _dirs, files in os.walk(str(root)):
        for name in sorted(files):
            path = os.path.join(base, name)
            low = name.lower()
            try:
                if low.endswith((".fa", ".fasta", ".fas")):
                    seqs += mpnn_rows(path)
                elif low.endswith("_summary_confidences.json"):
                    scored += af3_rows(path)
                elif low.endswith(".csv"):
                    tables += csv_rows(path)
                else:
                    skipped += 1
            except (OSError, UnicodeError):
                skipped += 1
    seqs.sort(key=lambda r: (r["file"], r["record"]))
    return {"sequences": seqs, "scored": scored, "tables": tables, "skipped": skipped,
            "columns": columns(seqs)}


def columns(rows):
    """The columns a table of sequences should show, in a fixed order, his always present."""
    order = ["name", "length", "his", "his_pct", "score", "global_score", "seq_recovery", "T"]
    seen = set()
    for r in rows:
        seen.update(r)
    return [c for c in order if c in seen or c in ("his", "his_pct", "length")]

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
import io
import json
import math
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


def aa_pct(seq, letter):
    """What percent of a designed sequence is one amino acid. None when there is no sequence.

    One function because there were four, and three of them differ. Measured 2026-11-24:

        bd_funnel's _ala_pct (two identical copies)   strips "/", does NOT upper-case, no rounding
        bd_dualgate's alanine_pct                     does NOT strip "/", upper-cases, rounds to 2
        this module's own inline his_pct              does NOT strip "/", upper-cases, rounds to 2

    Each difference changes the number. `"/"` is the chain separator in a ProteinMPNN FASTA, and
    leaving it in the denominator dilutes the percentage of every multi-chain design, so it is
    stripped. Not upper-casing makes a lower-case sequence read as 0% alanine, which PASSES every
    alanine cutoff there is, so the case is folded. And the value is NOT rounded, because rounding
    before a comparison is how 30.004 becomes 30.0 and crosses a `<=` cutoff; a caller that wants
    two decimals for display rounds at the point of display.
    """
    aa = str(seq or "").replace("/", "").upper()
    if not aa:
        return None
    return 100.0 * aa.count(str(letter).upper()) / len(aa)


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
        his = aa_pct(seq, "H")
        row = {"file": os.path.basename(path), "record": i, "name": head.split(",")[0].strip(),
               "input": "sample" not in kv, "sequence": seq, "length": len(seq),
               "his": seq.upper().count("H"),
               "his_pct": 0.0 if his is None else round(his, 2)}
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


# ---------------------------------------------------------------------------
# The metrics table, in whichever dialect wrote it
#
# Three writers in this lab produce the same table and name its columns three ways. Measured
# 2026-11-24:
#
#   bd_core/scripts/filter_structures.py  report.tsv    TSV   file,   keep (bool) + why, iptm, plddt
#   bd_core/scripts/combine_targets.py    combined.tsv  TSV   design, keep + why, weakest,
#                                                             <metric>_<label>, file_<label>
#   bd_funnel, bd_dualgate                af3_metrics*  CSV   structure / design_id,
#                                                             status + fail_reason, ipTM, pLDDT,
#                                                             and <label>_<metric>
#
# Nothing here renames a column in any pipeline. This is the READER, so that one rank can be
# written once instead of four times, and so a per-target column can be read in either prefix
# order while that choice is still open.
#
# Why a reader came before anything else: 11 of the 16 harvest scripts in bd_funnel derive their
# header from "fieldnames=list(rows[0].keys())", so today the schema is whatever the first row
# happened to have. A column renamed upstream does not break anything -- it propagates, and the
# ranking is then of something else. That is the only silent failure in the whole set.
# ---------------------------------------------------------------------------

#: canonical name -> the DISTINCT spellings found in files this lab has actually written.
#:
#: Case is folded on lookup, so a spelling is listed once in lower case and `ipTM`, `pLDDT`,
#: `Rama_Outlier_Pct` and `Ranking_Score` are all read by the entry that names them in lower case.
#: Listing a case variant beside it would add nothing and invite reading the two as separate
#: columns; `test_no_two_spellings_differ_only_in_case` keeps them out.
#:
#: Two spellings are aliased ONLY when they are the same quantity in the same units. Three
#: deliberately are not:
#:
#: - "file" is NOT an alias of "design". A file name is not an identity, and turning one into the
#:   other is exactly what design_id is for. They also co-occur: combine_targets.py writes "design"
#:   beside "file_<label>".
#: - "keep" is NOT an alias of "status". One is a bool, the other is PASS/FAIL text, and a column
#:   holding both would have to be read twice anyway. verdict() reads either and answers once.
#: - pLDDT's two SCALES are not reconciled here. scripts/_metrics.py owns normalising 0-1 against
#:   0-100; this module only reads, and plddt_scale() reports which scale a table is on so a rank
#:   can refuse a mixed one instead of averaging across both.
ALIASES = {
    "design":        ("design", "structure", "design_id"),
    "file":          ("file",),
    "iptm":          ("iptm",),
    "ptm":           ("ptm",),
    "plddt":         ("plddt",),
    "ipsae":         ("ipsae",),
    "ipsae_d0chn":   ("ipsae_d0chn",),
    "pdockq":        ("pdockq",),
    # The `_pct` stays in the canonical name. Dropping it would leave a column whose unit lives
    # only in the reader's head, which is the pLDDT scale mistake in miniature.
    # `ala_pct` and `rmsd_a` are not predictor output: they are computed locally and written into the
    # ranked table, and four shortlist scripts cut on them. The `_a` is Angstrom, kept in the name
    # for the same reason `_pct` is: a column whose unit lives only in the reader's head is the
    # pLDDT scale mistake waiting to happen again.
    "ala_pct":       ("ala_pct",),
    "rmsd_a":        ("rmsd_a",),
    "rama_favored_pct": ("rama_favored_pct",),
    "rama_outlier_pct": ("rama_outlier_pct",),
    "ranking_score": ("ranking_score",),
    "has_clash":     ("has_clash",),
    # The annotation columns a RANKED table carries beside the metrics. Added 2026-11-24, when the
    # shortlist layer went looking for the sequence and found it under three names: the funnel writes
    # `binder_seq`, bd_dualgate writes `Sequence`, and `mpnn_rows` writes `sequence`. One quantity.
    "sequence":      ("sequence", "binder_seq"),
    "rank":          ("rank",),
    "target":        ("target",),
    "backbone":      ("backbone",),
    "run_id":        ("run_id",),
    "global_score":  ("global_score", "mpnn_score", "mpnn_global_score"),
    "seq_recovery":  ("seq_recovery",),
    "hotspot_dist":  ("hotspot_dist", "hotspot_contacts"),
    "all_hotspots_pass": ("all_hotspots_pass",),
    "monomer_rama_outlier_pct": ("monomer_rama_outlier_pct",),
    "rmsd_source":   ("rmsd_source",),
    "status":        ("status", "combined_status"),
    "keep":          ("keep",),
    "why":           ("why", "fail_reason"),
    "weakest":       ("weakest",),
    "weakest_side":  ("weakest_side",),
    "source":        ("source",),
}

#: The metrics a per-target column may carry, i.e. what can appear either side of a target label.
#:
#: The last four arrived on 2026-11-24, and their absence was a real defect, not an omission for
#: later: bd_dualgate's ranked table writes EIGHT metrics per target and this tuple listed four of
#: them, so `per_target` silently left `Rama_Outlier_Pct_Primary` out of `row["targets"]`. Step 2's
#: ranking never noticed because it only ranks on ipTM and pLDDT; the shortlist layer, which cuts on
#: Ramachandran across both targets, got an empty value and dropped every binder as "not measured".
#: `test_per_target_covers_every_per_target_column_in_the_real_file` re-derives the set from the real
#: header so this cannot go quietly stale again.
PER_TARGET = ("status", "iptm", "ptm", "plddt", "ipsae", "ipsae_d0chn", "pdockq", "file", "why",
              "ranking_score", "rama_favored_pct", "rama_outlier_pct", "hotspot_dist")

#: Markers a tool writes to mean "this was not measured". "MISSING" is NOT one of them: it is a real
#: status value in bd_dualgate's combined CSV and that word is the only record of why a row is empty.
NO_VALUE = ("", "na", "n/a", "none", "null", "-")

_SEED_SAMPLE = re.compile(r"_seed-\d+_sample-\d+$")
_BASENAME = re.compile(r"^.*[\\/]")


def _build_field_of():
    """spelling -> canonical name, refusing a spelling that two fields claim.

    This raises at import rather than resolving the clash, because a clash resolved by dict order
    would send one field's numbers into another field's column and the table would still look
    right. A constant that is wrong this way must not be allowed to load.
    """
    out = {}
    for canon, spellings in ALIASES.items():
        for s in spellings:
            prior = out.get(s.lower())
            if prior is not None and prior != canon:
                raise ValueError("the column spelling %r is claimed by both %r and %r"
                                 % (s, prior, canon))
            out[s.lower()] = canon
    return out


FIELD_OF = _build_field_of()


def _cell(v):
    """One cell: a finite float, a string, or None for "not measured".

    A non-finite float becomes None on purpose. NaN compares False against every threshold, so a
    gate reading it rejects nothing, and inf clears every floor by being genuinely larger. Neither
    may enter a table that a rank will sort.
    """
    if not isinstance(v, str):
        return v
    s = v.strip()
    if s.lower() in NO_VALUE:
        return None
    try:
        f = float(s)
    except ValueError:
        return s
    return f if math.isfinite(f) else None


def parse(text):
    """Rows of a metrics table from its text, every known column under its canonical name.

    CSV or TSV, decided by whether the HEADER holds a tab rather than by the file's extension: the
    three writers disagree on both, and the header is the one that cannot lie. An unknown column is
    kept under the name it had, never dropped and never guessed at, because Stage 5's jalpha_*
    columns and whatever arrives next are real data this reader has no opinion about.
    """
    lines = text.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        return []
    delim = "\t" if "\t" in lines[0] else ","
    rows = []
    for rec in csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delim):
        row = {}
        for key, val in rec.items():
            if key is None or not str(key).strip():
                continue
            name = str(key).strip()
            row[FIELD_OF.get(name.lower(), name)] = _cell(val)
        if row:
            rows.append(row)
    return rows


def read(path):
    """parse() over a file, with the table's own name on each row as _table.

    The provenance key is underscored because "file" is a real column in bd_core's own report.tsv,
    and a synthetic one of the same name would overwrite it.
    """
    with open(str(path), "r", encoding="utf-8", errors="replace", newline="") as fh:
        rows = parse(fh.read())
    name = os.path.basename(str(path))
    for row in rows:
        row["_table"] = name
    return rows


def split_target_column(name, labels):
    """(canonical metric, label) for a per-target column, or (None, None).

    Both orders are accepted: bd_core writes <metric>_<label> and bd_dualgate writes
    <label>_<metric>. Reading only one would force that choice now, with no writer to make it for;
    reading both leaves it to the step that first writes such a column.
    """
    low = str(name).strip().lower()
    for lab in labels:
        tag = str(lab).strip().lower()
        if not tag:
            continue
        rests = []
        if low.startswith(tag + "_"):
            rests.append(low[len(tag) + 1:])
        if low.endswith("_" + tag):
            rests.append(low[:-(len(tag) + 1)])
        for rest in rests:
            metric = FIELD_OF.get(rest)
            if metric in PER_TARGET:
                return metric, str(lab)
    return None, None


def per_target(rows, labels):
    """Rows with their per-target columns gathered under "targets": {label: {metric: value}}.

    A row keeps every column that is not per-target, including ones this module does not know. Each
    label always gets an entry, even an empty one, so a caller never has to tell "no column for that
    target" from "that target was not asked for".

    IDEMPOTENT, and that is not a nicety. This MOVES the flat `ipTM_Primary` columns into `targets`,
    so a second pass sees none of them and used to build a fresh empty `targets` that overwrote the
    full one. `harvest.rank` calls this itself whenever it is given labels, and a caller that
    gathered the targets first in order to filter on them is a normal thing to do, so the second
    call was reachable from any composition of the two. Found on 2026-11-24 by the local executor,
    which is the third consumer: every per-target value silently became "not measured", and a
    shortlist cutting on Ramachandran across both targets then kept nothing.
    """
    labels = [str(l) for l in labels if str(l).strip()]
    out = []
    for row in rows:
        before = row.get("targets")
        before = before if isinstance(before, dict) else {}
        targets = dict((lab, dict(before[lab]) if isinstance(before.get(lab), dict) else {})
                       for lab in labels)
        rest = {}
        for key, val in row.items():
            if key == "targets":
                continue
            metric, lab = split_target_column(key, labels)
            if metric:
                targets[lab][metric] = val
            else:
                rest[key] = val
        rest["targets"] = targets
        out.append(rest)
    return out


def verdict(row):
    """True, False or None for a row's own pass/fail, from "status" or from "keep".

    None means NOT MEASURED, and it is never a pass. bd_dualgate writes primary_status=MISSING for a
    design whose aggregate CIF the hotspot stage moved away, and that is neither a pass nor a design
    that failed on its numbers: it has no numbers. A reader folding it into False would make "did
    not bind the intended patch" and "was never scored" the same row.
    """
    status = row.get("status")
    if isinstance(status, str):
        low = status.strip().lower()
        if low in ("pass", "passed", "ok", "true"):
            return True
        if low in ("fail", "failed", "false"):
            return False
        return None
    keep = row.get("keep")
    if isinstance(keep, bool):
        return keep
    if isinstance(keep, str):
        low = keep.strip().lower()
        if low in ("true", "yes", "1"):
            return True
        if low in ("false", "no", "0"):
            return False
    if keep in (0.0, 1.0):
        return bool(keep)
    return None


def design_id(name):
    """The canonical design identity for a structure path, file name or table cell.

    The operations, in this order, match the three copies already in the pipelines
    (launch_opt.py:2792 and :3832, logically identical 1040 lines apart, plus
    bd_dualgate/scripts/update_best_binders.py): take the base name, drop one extension, drop a
    trailing _model, drop a trailing _seed-N_sample-M, upper-case.

    Both separators are stripped explicitly rather than by os.path.basename, because the column
    holds a path written on the cluster and is read on Windows.
    """
    if name is None:
        return ""
    stem = _BASENAME.sub("", str(name).strip())
    stem = os.path.splitext(stem)[0]
    if stem.endswith("_model"):
        stem = stem[:-6]
    stem = _SEED_SAMPLE.sub("", stem)
    return stem.upper()


def plddt_scale(rows, field="plddt"):
    """"percent", "fraction", "mixed" or "" for a table's pLDDT column. Reports, never converts.

    Three forks of one script multiplied pLDDT by 100 and two did not, all tagging the result
    _ma_qa_metric.type pLDDT (see bd_core/CLAUDE.md). Converting here would hide which table is
    which; a rank that averages 0.85 against 85.0 is the failure worth refusing, and it can only
    refuse what it can name.
    """
    seen = set()
    for row in rows:
        v = row.get(field)
        if isinstance(v, float):
            seen.add("fraction" if v <= 1.0 else "percent")
    if len(seen) == 1:
        return seen.pop()
    return "mixed" if seen else ""

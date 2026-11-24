"""Cut a ranked table down to a shortlist: column, operator, value. Stdlib only, no writes.

Five scripts in this lab do this, and they are one operation five times: read the ranked CSV, keep
the rows clearing a cutoff on a named column, say how many survived.

    bd_funnel/scripts/filter_low_ala_binders_opt.py     306 lines   ala_pct < 30
    bd_funnel/scripts/filter_zero_rama_binders_opt.py   124         rama_outlier_pct == 0
    bd_funnel/scripts/filter_top_binders_opt.py         250         ala <= 30, rama < 1, rmsd < 1.5
    bd_funnel/scripts/prune_best_binders_opt.py         128         rama < 1, rmsd < 2, DESTRUCTIVE
    bd_dualgate/scripts/filter_shortlist.py              93         rama < 1 on BOTH targets, ala <= 30

Measured 2026-11-24, and this is the honest accounting of those 901 lines: **234 of them (26%) are
two more copies of `_write_xlsx`**, on top of the original in `update_best_binders_opt.py`. That is
step 5's problem, not this module's, and it is not counted as something a filter replaces. What this
module replaces is the DECIDING: roughly 15 lines per script of predicate, plus the part none of them
has, which is being able to say WHY a binder was dropped.

Three things the five disagreed about, each of which this module turns into data:

- **The same 30% alanine cutoff is `<` in one script and `<=` in another**, and both docstrings say
  "30%". They label themselves, too: `filter_low_ala` says "exclusive" and `filter_top_binders` says
  "inclusive". So they are deliberately different cutoffs with the same number, which is exactly why
  the operator has to be data and not a character buried in an `if`.
- **`rmsd_A` is `< 1.5` in the shortlist and `< 2.0` in the destructive prune.** Different purposes,
  defensible, but nothing said so: one of them deletes files.
- **`rama_outlier_pct == 0.0` is exact float equality.** It works, but `le 0` is the same test on a
  quantity that cannot be negative and does not invite a reader to wonder about 1e-17. Both spell.

What this module does NOT decide: the VALUE. `bd_core/CLAUDE.md` is explicit that a threshold is a
scientific choice belonging to the pipeline that makes it, so a `Cut` with no value REFUSES to run
rather than falling back to a number from this file. The catalogue below carries the shape of each
existing shortlist (which column, which operator, which parameter name) and no numbers at all.
"""
import re

from . import metrics

#: operator name -> (symbol, does the row pass). Named rather than symbolic in the catalogue, so a
#: shortlist written down as JSON reads as words and cannot be mistaken for a typo.
OPS = {
    "lt": ("<", lambda v, t: v < t),
    "le": ("<=", lambda v, t: v <= t),
    "gt": (">", lambda v, t: v > t),
    "ge": (">=", lambda v, t: v >= t),
    "eq": ("==", lambda v, t: v == t),
    "ne": ("!=", lambda v, t: v != t),
}

#: The symbols a person types. Longest first, because "<" is a prefix of "<=".
SYMBOLS = ("<=", ">=", "!=", "==", "<", ">", "=")

_SYMBOL_OP = {"<": "lt", "<=": "le", ">": "gt", ">=": "ge", "==": "eq", "=": "eq", "!=": "ne"}

_SPEC = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(<=|>=|!=|==|=|<|>)\s*(-?[0-9.]+)\s*$")


class Cut(object):
    """One cutoff: a column, an operator, and a value the caller supplies.

    `every_target` is the AND-gate of the shortlist layer. For a per-target column, requiring the cut
    on EVERY label is bd_dualgate's rule in words: "a cross-reactive binder needs clean backbone
    geometry against both, not just one". Requiring it on ANY label is a different shortlist, so the
    choice is on the cut and not on the function that reads it.
    """

    __slots__ = ("field", "op", "value", "every_target")

    def __init__(self, field, op, value=None, every_target=True):
        if op not in OPS:
            raise ValueError("unknown operator %r, expected one of %r" % (op, tuple(OPS)))
        self.field = metrics.FIELD_OF.get(str(field).strip().lower(), str(field).strip())
        self.op = op
        self.value = value
        self.every_target = bool(every_target)

    def with_value(self, value):
        """The same cut with a value filled in. Cuts are not mutated, so a catalogue row stays bare."""
        return Cut(self.field, self.op, value, self.every_target)

    def __repr__(self):
        v = "?" if self.value is None else ("%g" % self.value)
        return "%s %s %s" % (self.field, OPS[self.op][0], v)

    def __eq__(self, other):
        return (isinstance(other, Cut) and (self.field, self.op, self.value, self.every_target)
                == (other.field, other.op, other.value, other.every_target))

    def __hash__(self):
        return hash((self.field, self.op, self.value, self.every_target))


def cut(text, every_target=True):
    """A Cut from text a person typed: `"ala_pct<=30"`, `"rama_outlier_pct < 1"`, `"iptm >= 0.7"`.

    The column name goes through `metrics.FIELD_OF`, so `Rama_Outlier_Pct` and `rama_outlier_pct` are
    one cut and a shortlist written against either dialect works.
    """
    m = _SPEC.match(str(text or ""))
    if not m:
        raise ValueError("cannot read %r as a cutoff; expected something like 'ala_pct<=30'" % (text,))
    field, symbol, value = m.group(1), m.group(2), m.group(3)
    try:
        number = float(value)
    except ValueError:
        raise ValueError("cannot read %r as a number in the cutoff %r" % (value, text))
    return Cut(field, _SYMBOL_OP[symbol], number, every_target)


def cuts(specs, every_target=True):
    """Several Cuts, from a list of specs or one comma-separated string."""
    if isinstance(specs, str):
        specs = [s for s in specs.split(",") if s.strip()]
    out = []
    for s in specs:
        out.append(s if isinstance(s, Cut) else cut(s, every_target))
    return tuple(out)


def _values(row, field, labels):
    """Every value this row holds for a column: the plain one, or one per target label.

    A per-target column is looked up through `harvest`'s own shape (`row["targets"]`) when the row
    went through `metrics.per_target`, and otherwise by both prefix orders directly, so a cut works
    on a row whichever way it was read.
    """
    if field in row:
        return [row.get(field)], False
    targets = row.get("targets")
    if labels and isinstance(targets, dict):
        found = [(targets.get(lab) or {}).get(field) for lab in labels
                 if field in (targets.get(lab) or {})]
        if found:
            return found, True
    if labels:
        found = []
        for lab in labels:
            for spelling in ("%s_%s" % (field, lab), "%s_%s" % (lab, field)):
                for key in row:
                    if str(key).lower() == spelling.lower():
                        found.append(row[key])
                        break
        if found:
            return found, True
    return [None], False


def check(row, one_cut, labels=()):
    """(passes, why) for one cut on one row. `why` is "" when it passed.

    A value that is MISSING fails, and that is the behaviour all five scripts already have: each one
    excludes a row whose cutoff column is empty or unparseable. It is restated here because it is
    the right rule and the easy one to lose: `metrics.verdict` says None is never a pass, and a
    binder whose Ramachandran was never computed has not been shown to have clean geometry.
    """
    if one_cut.value is None:
        raise ValueError("the cut %r has no value; a threshold is the pipeline's to supply, never "
                         "this library's" % (one_cut,))
    values, per_target = _values(row, one_cut.field, labels)
    ok, test = OPS[one_cut.op]
    results = []
    for raw in values:
        v = metrics._cell(raw) if isinstance(raw, str) else raw
        if v is None or isinstance(v, str):
            results.append((False, "%s not measured" % one_cut.field))
            continue
        try:
            passed = test(float(v), float(one_cut.value))
        except (TypeError, ValueError):
            results.append((False, "%s is not a number" % one_cut.field))
            continue
        results.append((True, "") if passed
                       else (False, "%s %g fails %s" % (one_cut.field, float(v), one_cut)))
    if per_target and not one_cut.every_target:
        if any(r[0] for r in results):
            return True, ""
        return False, "; ".join(sorted({r[1] for r in results if r[1]}))
    for passed, why in results:
        if not passed:
            return False, why
    return True, ""


def passes(row, spec, labels=()):
    """(passes, why) for a whole shortlist. `why` names the FIRST cut the row failed.

    Naming the reason is the thing none of the five scripts can do: they print counts, so a binder
    that vanished between two runs of a filter cannot be explained without re-reading the CSV by
    hand. Nothing else about the decision changes.
    """
    for one in spec:
        ok, why = check(row, one, labels)
        if not ok:
            return False, why
    return True, ""


def apply(rows, spec, labels=()):
    """(kept, dropped). Each dropped row is a copy carrying `dropped_by`, the reason it failed.

    Returns copies, so the caller's rows are untouched and a dry run is the default shape of using
    this: nothing here deletes a file or rewrites a table.
    """
    kept, dropped = [], []
    for row in rows:
        ok, why = passes(row, spec, labels)
        if ok:
            kept.append(row)
        else:
            out = dict(row)
            out["dropped_by"] = why
            dropped.append(out)
    return kept, dropped


def tally(dropped):
    """{reason: count} over dropped rows, worst offender first when a caller sorts it.

    Useful for the one line a filter should print and none of them does: not "12 of 60 survived" but
    which cutoff did the work.
    """
    out = {}
    for row in dropped:
        why = row.get("dropped_by") or "unexplained"
        out[why] = out.get(why, 0) + 1
    return out


def ala_pct(row, field="sequence"):
    """A row's alanine percentage, from its sequence, through the one composition function.

    Here rather than in a pipeline because three of the five scripts compute it themselves and they
    do not agree (see `metrics.aa_pct`). A row that already carries `ala_pct` keeps it: the column
    may have been written when the sequence was still available.
    """
    if row.get("ala_pct") is not None:
        v = metrics._cell(row["ala_pct"]) if isinstance(row["ala_pct"], str) else row["ala_pct"]
        if isinstance(v, float):
            return v
    for key in (field, "sequence", "binder_seq"):
        seq = row.get(key)
        if seq:
            return metrics.aa_pct(seq, "A")
    return None


def with_ala_pct(rows, field="sequence"):
    """Rows with `ala_pct` filled in where a sequence allows it. New dicts; input untouched."""
    out = []
    for row in rows:
        new = dict(row)
        new["ala_pct"] = ala_pct(row, field)
        out.append(new)
    return out


#: The five existing shortlists, as SHAPES with no numbers. Each value is the cuts in the order the
#: original script tests them, and `PARAMS` names the flag each threshold arrives on, so migrating a
#: script is reading one row rather than re-deriving its predicate.
#:
#: No default values, deliberately. `check` refuses a Cut whose value is None, so a forgotten
#: threshold is an error at the call and never a number this library chose for a pipeline.
SHORTLISTS = {
    "low_ala": (Cut("ala_pct", "lt"),),
    "zero_rama": (Cut("rama_outlier_pct", "le"),),
    "top_binders": (Cut("ala_pct", "le"), Cut("rama_outlier_pct", "lt"), Cut("rmsd_a", "lt")),
    "prune": (Cut("rama_outlier_pct", "lt"), Cut("rmsd_a", "lt")),
    "dual_shortlist": (Cut("rama_outlier_pct", "lt", every_target=True), Cut("ala_pct", "le")),
}

#: shortlist name -> {field: the flag the original script takes the threshold on}. Kept beside the
#: shapes because the names differ per script (`--threshold`, `--ala-max`, `--ala-pct-max` are all
#: the same cutoff) and a migration has to map them without guessing.
PARAMS = {
    "low_ala": {"ala_pct": "--threshold"},
    "zero_rama": {"rama_outlier_pct": "(fixed at 0 in the original, now a value)"},
    "top_binders": {"ala_pct": "--ala-max", "rama_outlier_pct": "--rama-max", "rmsd_a": "--rmsd-max"},
    "prune": {"rama_outlier_pct": "--rama-max", "rmsd_a": "--rmsd-max"},
    "dual_shortlist": {"rama_outlier_pct": "--rama-outlier-max", "ala_pct": "--ala-pct-max"},
}


def shortlist(name, values):
    """A named shortlist with its thresholds filled in: `shortlist("top_binders", {"ala_pct": 30})`.

    Every cut must get a value. A missing one raises here, naming the field, rather than at the first
    row it would have silently let through.
    """
    if name not in SHORTLISTS:
        raise ValueError("unknown shortlist %r, expected one of %r" % (name, tuple(SHORTLISTS)))
    out = []
    for one in SHORTLISTS[name]:
        if one.field not in values or values[one.field] is None:
            raise ValueError("shortlist %r needs a value for %s (the original took it on %s)"
                             % (name, one.field, PARAMS[name].get(one.field, "a flag")))
        out.append(one.with_value(values[one.field]))
    return tuple(out)

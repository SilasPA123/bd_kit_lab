"""Rank what a run produced: one winner per backbone, best first. Stdlib only, local files only.

This is the second half of `metrics.py`. That module reads the table; this one decides which row of
it wins and in what order. Nothing here opens an SSH connection, copies a structure or writes a
file: it takes rows and returns rows, so a wrong ranking costs a re-run of a function.

Four scripts in this lab do this, and they are the same operation four times:

    bd_funnel/scripts/select_best_unique_binders_opt.py   131 lines   one run
    bd_funnel/scripts/rank_best_binders_opt.py            121 lines   several runs' summaries
    bd_funnel/scripts/update_best_binders_opt.py          690 lines   every run + cross-run dedup
    bd_dualgate/scripts/update_best_binders.py            220 lines   every run, two targets

Measured 2026-11-24, and this is why the shared copy was worth writing: the four do not agree.

- `update_best_binders_opt.py` holds TWO answers for one number. `_best_per_backbone` (line 262)
  reads `float(row.get("ipTM") or -1)`; `_rank_key` (line 497) reads `_to_float(...) or -1`. For an
  ipTM of exactly 0.0 the second gives **-1**, because 0.0 is falsy. The grouping and the sort in
  one file therefore disagree about the same design, and 0.0 is not a hypothetical: it is what the
  Biohub fork writes for a single chain, which is the whole reason `fold_esmfold2.py` carries
  `if len(chains) <= 1: iptm = None`.
- The two pipelines filter at different moments, and that DISCARDS designs. See `passing=` below.
- `-1` as the missing-value sentinel only works while every metric is higher-is-better and never
  negative. One lower-is-better metric (rama_outlier_pct) and the sentinel becomes the best score
  in the table.

So this module is not a tidier copy of any of them. It is the one that holds together.
"""
import math

from . import metrics

#: Metrics whose larger value is the better one. Everything else is assumed lower-is-better, which
#: is the safe default: naming a metric here is a scientific claim and silence should not make one.
HIGHER_IS_BETTER = ("iptm", "ptm", "plddt", "ipsae", "ipsae_d0chn", "pdockq", "ranking_score",
                    "rama_favored_pct")

#: The default ranking: ipTM, then pLDDT to break a tie. What all four scripts use.
DEFAULT_FIELDS = ("iptm", "plddt")

#: How several targets' values for one metric become one number.
COMBINES = ("min", "mean", "max", "first")

_WORSE_THAN_ANY = -math.inf


def _sortable(value, field):
    """One metric as a number where LARGER is always better, and "not measured" is always last.

    Two decisions worth keeping. A lower-is-better metric is negated rather than special-cased at
    the comparison, so the whole rank key stays one plain tuple and `>` means "better" everywhere.
    And the missing value is -inf, not the `-1` the four scripts use: -1 is only safely "worst"
    while every metric is positive and higher-is-better, and it silently becomes the BEST score the
    moment a lower-is-better column is ranked on.

    -inf never reaches a table. `metrics._cell` turns a non-finite CELL into None on purpose, and
    that still holds: this value exists inside a comparison and is never written anywhere.
    """
    if value is None or isinstance(value, str):
        return _WORSE_THAN_ANY
    try:
        v = float(value)
    except (TypeError, ValueError):
        return _WORSE_THAN_ANY
    if not math.isfinite(v):
        return _WORSE_THAN_ANY
    return v if field in HIGHER_IS_BETTER else -v


def combine(values, mode):
    """Several targets' values for one metric, as one. None when nothing was measured.

    `min` is the weakest-link rule this lab ranks dual-target binders by: a cross-reactive binder is
    only as good as its worse side, and ranking by the mean lets one excellent target hide one that
    does not bind. It mirrors BindCraft's own `w_i proportional to softmax(loss_i / T)` weighting,
    so the generator and the ranking are not arguing.

    A target with no value is SKIPPED, not counted as zero. Counting it as zero would make "the
    secondary fold was never run" read as "the secondary fold failed", and those are different
    designs. `first` exists for the single-target case and takes the first value present.
    """
    if mode not in COMBINES:
        raise ValueError("unknown combine mode %r, expected one of %r" % (mode, COMBINES))
    clean = []
    for v in values:
        if v is None or isinstance(v, str):
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            clean.append(f)
    if not clean:
        return None
    if mode == "min":
        return min(clean)
    if mode == "max":
        return max(clean)
    if mode == "mean":
        return sum(clean) / len(clean)
    return clean[0]


def values_of(row, field, labels=()):
    """Every value a row holds for one metric: one per target label, or the row's own single value.

    A row that went through `metrics.per_target` carries its per-target numbers under `targets`; one
    that did not carries the metric at the top level. Both are read here so a caller hands over
    whatever `metrics.read` gave it without first knowing which shape it is.
    """
    if not labels:
        return [row.get(field)]
    targets = row.get("targets") or {}
    return [(targets.get(lab) or {}).get(field) for lab in labels]


def rank_key(row, fields=DEFAULT_FIELDS, labels=(), mode="min"):
    """A row's place in the ranking, as a tuple where bigger is better throughout.

    Compare with `>` and sort with `reverse=True`. Equal keys keep the order they came in, which is
    what every one of the four scripts does (`max()` and a `reverse=True` sort are both stable, and
    the two hand-rolled loops use a strict `>`), and which of two tied binders is rank 1 is exactly
    the kind of thing that must not change quietly.
    """
    return tuple(_sortable(combine(values_of(row, f, labels), mode), f) for f in fields)


def backbone_of_structure(structure):
    """The physical backbone a funnel-style `structure` column points at.

    Two strips, and neither is cosmetic. The first path component is the backbone directory; the
    `_top<N>` suffix only disambiguates SEVERAL originally-passing sequences that one source run
    produced for ONE physical backbone (`select_best_mpnn_seq` off, or benchmark/combined mode
    modelling every sequence), so `RFD_35_top1` and `RFD_35_top5` are one backbone with two
    sequences tried on it, not two designs. Counting them as two inflates every unique-binder
    number in the pipeline.
    """
    s = str(structure or "").strip().replace("\\", "/")
    if not s:
        return ""
    head = s.split("/", 1)[0]
    i = head.rfind("_top")
    if i > 0 and head[i + 4:].isdigit():
        return head[:i]
    return head


def backbone_of_design(design_id):
    """The backbone a dualgate-style `design_id` belongs to: everything before the last `_seq<N>`.

    Returns "" for an id with no `_seq<N>`, which is how the original reads it too: such a row is
    not a per-sequence design and has no backbone to group under. The caller decides whether that
    is a skip or an error, because here it is just absent data.
    """
    s = str(design_id or "").strip()
    if "_seq" not in s:
        return ""
    head, tail = s.rsplit("_seq", 1)
    return head if tail.isdigit() else ""


def qualify(key, run_id):
    """A backbone key in the one namespace both forms of it live in.

    A backbone named in its OWN run's table is bare (`RFD_174`); the same physical backbone named
    from a rerun bundle, which re-modelled an alternate sequence for it, already carries the
    originating run's id (`20260609_101112__RFD_174`). Prefixing only the bare ones puts both in one
    namespace, so cross-run grouping sees one backbone instead of two. Without this the same binder
    is counted twice, once per table that mentions it.
    """
    key = str(key or "")
    if not key:
        return ""
    if _looks_like_run_id(key):
        return key
    return "%s__%s" % (run_id, key) if run_id else key


def _looks_like_run_id(key):
    """True when `key` already starts with a `YYYYMMDD_HHMMSS` run id."""
    if len(key) < 15 or key[8] != "_":
        return False
    return key[:8].isdigit() and key[9:15].isdigit()


def group_best(rows, key, fields=DEFAULT_FIELDS, labels=(), mode="min"):
    """One winner per group, in the order the groups were first seen.

    `key` is called on each row and may return anything hashable; a row whose key is None or "" is
    DROPPED, because an ungrouped row in a per-backbone table is a row whose backbone could not be
    read, and quietly ranking it as its own group would turn a parse failure into a new binder.

    First-wins on a tie, matching all four originals.
    """
    order, best = [], {}
    for row in rows:
        k = key(row)
        if k is None or k == "":
            continue
        rk = rank_key(row, fields, labels, mode)
        if k not in best:
            order.append(k)
            best[k] = (rk, row)
        elif rk > best[k][0]:
            best[k] = (rk, row)
    return [best[k][1] for k in order]


def order_by_rank(rows, fields=DEFAULT_FIELDS, labels=(), mode="min"):
    """The rows, best first. Stable, so tied rows keep the order they arrived in."""
    return sorted(rows, key=lambda r: rank_key(r, fields, labels, mode), reverse=True)


def rank(rows, key=None, fields=DEFAULT_FIELDS, labels=(), mode="min", passing=None):
    """The whole ranking: filter, group, pick, sort, number. Returns new dicts, never mutating input.

    Each returned row is a copy of its winner with `rank` (1-based) and `rank_key` added.

    `passing` decides WHEN a failing design leaves, and the two pipelines answer differently, so it
    cannot have one built-in answer:

      None        rank everything. Nothing is dropped for failing.
      "rows"      drop failing rows, THEN group. A design that passed is never lost.
      "winners"   group over all rows, then drop a group whose winner failed.

    `bd_dualgate` does "rows" and `bd_funnel` does "winners", and the difference is not cosmetic: in
    "winners" a PASSING design is discarded when a sibling sequence on the same backbone scored
    higher and failed. That is defensible (the backbone's best result is the one that failed) but it
    is a scientific choice, so it is named here rather than inherited from whichever script was
    copied. "rows" is the default because it never throws away a design that cleared the gate.

    A verdict of None, which is what `metrics.verdict` returns for a row that was never measured,
    counts as NOT passing. "not measured" is not a pass.
    """
    if passing not in (None, "rows", "winners"):
        raise ValueError("passing must be None, 'rows' or 'winners', not %r" % (passing,))

    rows = list(rows)
    if labels:
        rows = metrics.per_target(rows, labels)

    if passing == "rows":
        rows = [r for r in rows if metrics.verdict(r) is True]

    if key is not None:
        rows = group_best(rows, key, fields, labels, mode)

    if passing == "winners":
        rows = [r for r in rows if metrics.verdict(r) is True]

    out = []
    for i, row in enumerate(order_by_rank(rows, fields, labels, mode), start=1):
        new = dict(row)
        new["rank"] = i
        new["rank_key"] = rank_key(row, fields, labels, mode)
        out.append(new)
    return out


def rank_within(rows, group_by, fields=DEFAULT_FIELDS, labels=(), mode="min"):
    """{group: [its rows, best first, each numbered from 1]}. Groups in first-seen order.

    The four scripts all carry this loop, and it is a DIFFERENT operation from `group_best` even
    though it starts the same way: `group_best` keeps one row per group, this keeps them all and
    numbers them inside the group. bd_funnel ranks per target so each target's shortlist reads 1..N
    of its own; nobody wants to be told their best ITSN2 binder is number 24.

    `group_by` is a callable or a column name. A row whose group is None or "" is dropped, for the
    same reason as in `group_best`: an unlabelled row in a per-target tree has nowhere to be written.
    """
    key = group_by if callable(group_by) else (lambda r: r.get(group_by))
    groups = {}
    for row in rows:
        g = key(row)
        if g is None or g == "":
            continue
        groups.setdefault(g, []).append(row)
    out = {}
    for g, members in groups.items():
        out[g] = rank(members, fields=fields, labels=labels, mode=mode)
    return out


def rank_prefix(rank_number, total, min_width=2):
    """The zero-padded rank a ranked file name starts with: `rank_prefix(3, 120)` is `"003"`.

    Wide enough for the whole group, so a plain directory listing is already in ranked order. Without
    the padding `10_x.cif` sorts before `2_x.cif` and the folder lies about the ranking, which is the
    entire point of putting the rank in the name.

    `min_width` is the floor both conventions in this lab need: bd_funnel uses
    `max(2, len(str(total)))` and bd_dualgate writes a fixed `%03d`, which is this with `min_width=3`.
    """
    width = max(int(min_width), len(str(int(total))))
    return str(int(rank_number)).zfill(width)


def columns(fields=DEFAULT_FIELDS, labels=()):
    """The per-target column names a ranked table is written with, in order.

    `<metric>_<label>`, which is the direction `scripts/combine_targets.py` already writes
    (`"%s_%s" % (a.metric, lab)`). It is stated once here because this is the first SHARED writer:
    `metrics.split_target_column` reads both orders so that nothing has to be renamed, but a table
    written in two directions is a table nobody can join, and bd_core already had a writer.
    """
    if not labels:
        return tuple(fields)
    return tuple("%s_%s" % (f, lab) for f in fields for lab in labels)

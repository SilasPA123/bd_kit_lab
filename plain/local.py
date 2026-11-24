"""The harvest steps that run HERE, on this machine. The only local writer in the kit. Stdlib only.

`metrics` reads, `harvest` ranks, `shortlist` cuts, and none of the three touches a file. This is
the one that acts, and the reason it exists at all rather than becoming another chain stage: `chain`
and `submit` know exactly one way to make something happen, `sbatch` on a login node, and every
harvest step in this lab runs on this laptop over CSVs that were already downloaded. There is
nothing to submit, so there was nothing to run them with.

The shape is deliberately the cluster's, one machine over:

    rows -> plan_tree(...) -> a Plan, printed or shown -> apply(plan, FileDoer(), confirm=True)
            plan_prune(...)

`plan_*` reads and nothing else, so a dry run is not a flag here, it is what you get by not calling
`apply`. That is the opposite of the originals, where `--dry-run` is opt-in and the default deletes.

Four things this knows that the sixteen scripts between them did not agree on:

- **A long path on Windows.** Measured on this machine on 2026-11-24: 73 files under
  `bd_dualgate/outputs/` sit at absolute paths over 260 characters, the longest at 275,
  `LongPathsEnabled` is 0, and `open()` on one of them raises FileNotFoundError, which says the
  file is missing when it is there. Three of the six tree builders prefix `\\\\?\\` and three do not.
  Every path this module hands to the filesystem goes through `long()`, in ONE place, because
  "writing a file on this machine" is exactly what this module is.
- **A declared header.** `table_text` writes the columns it was given, not `list(rows[0].keys())`.
  Eleven of the sixteen scripts derive the header from the first row, which is the only silent
  failure in the set: one row missing a key renames the file's columns.
- **Deleting only what this step wrote.** The originals open with
  `shutil.rmtree(out_dir, ignore_errors=True)` on a directory named by `--output-dir`, which takes
  anything else in it and does not report failing to. Instead each tree carries a MANIFEST of what
  the last run of that step put there, and a plan's removals are that list minus what is about to
  be written. A path that is not in the manifest is never removed, so pointing `--output-dir` at a
  folder with your own files in it costs nothing.
- **Containment.** The prune resolves `row["file"]` under the tree root and deletes it. That value
  comes out of a CSV, which is data: `../../..` in that column would delete outside the tree. Every
  source and destination here is checked against its root, the same guard `outputs.fetch` applies
  to a path the browser sent back.

What it does not do: no network, no ssh, no sbatch. A step that needs the cluster is a run, and
`plan` plus `submit` already own that path.
"""
import json
import math
import os
import shutil
from pathlib import Path

from . import harvest, metrics

#: What the last run of a step left in its tree. Read to know what may be removed, written last so
#: an interrupted apply leaves the OLD list in place: a file this step wrote is then still claimed
#: by the manifest, and the next plan offers to remove it. Losing the new list is recoverable;
#: losing the old one would orphan files nothing admits to owning.
MANIFEST = ".plain_tree.json"

#: Enough room to not fill the disk with the last copy. `apply` refuses rather than part-writes.
FREE_MARGIN = 64 * 1024 * 1024

KINDS = ("mkdir", "copy", "write", "remove")


def long(path):
    """`path` in the form Windows file APIs accept past the 260-character MAX_PATH limit.

    A no-op off Windows and on a path already prefixed. The prefix only works on a fully qualified
    path with no `.`, `..` or forward slashes, which is why `abspath` is not optional here.
    """
    s = str(path)
    if os.name != "nt" or s.startswith("\\\\?\\"):
        return s
    return "\\\\?\\" + os.path.abspath(s)


def _under(root, path):
    """`path` resolved under `root`, or None if it would land outside it.

    Lexical, on purpose: `os.path.realpath` would follow a symlink out of the tree and then report
    the escape as containment. Nothing here needs to resolve a link, and a check that can be
    satisfied by creating one is not a check.
    """
    base = os.path.abspath(str(root))
    full = os.path.abspath(os.path.join(base, str(path)))
    rel = os.path.relpath(full, base)
    if rel == os.pardir or rel.startswith(os.pardir + os.sep):
        return None
    return full


# ------------------------------------------------------------------ the four things it may do
class Action(object):
    """One file operation, as data. A list of these is a plan, and a plan does nothing."""

    __slots__ = ("kind", "dest", "src", "text", "bytes", "why")

    def __init__(self, kind, dest, src=None, text=None, bytes=0, why=""):
        if kind not in KINDS:
            raise ValueError("unknown action %r" % (kind,))
        self.kind = kind
        self.dest = str(dest)
        self.src = None if src is None else str(src)
        self.text = text
        self.bytes = int(bytes or 0)
        self.why = why

    def __repr__(self):
        return "<%s %s%s>" % (self.kind, self.dest, " <- " + self.src if self.src else "")

    def line(self):
        """One line for a review screen. The verb first, because that is what is being approved."""
        if self.kind == "copy":
            return "copy    %s  <-  %s" % (self.dest, self.src)
        if self.kind == "remove":
            return "REMOVE  %s%s" % (self.dest, ("   (%s)" % self.why) if self.why else "")
        if self.kind == "write":
            return "write   %s  (%d bytes)" % (self.dest, len(self.text or ""))
        return "mkdir   %s" % self.dest


class Doer(object):
    """The four things a harvest step does on this machine. Nothing else here may write.

    The same seam as `submit.Writer`, for the same reason: every call that changes the disk is in
    one class of four methods, so a test can be handed a double and a reader can check the list.
    """

    def mkdir(self, path):
        raise NotImplementedError

    def copy(self, src, dest):
        raise NotImplementedError

    def write(self, path, text):
        raise NotImplementedError

    def remove(self, path):
        raise NotImplementedError


class FileDoer(Doer):
    """Does it, through `long()` every time."""

    def mkdir(self, path):
        os.makedirs(long(path), exist_ok=True)

    def copy(self, src, dest):
        # Not shutil.copyfile: it calls os.stat on the names it was given, and a 275-character name
        # fails that stat with "No such file or directory" before any byte is read.
        with open(long(src), "rb") as fin, open(long(dest), "wb") as fout:
            shutil.copyfileobj(fin, fout)

    def write(self, path, text):
        with open(long(path), "w", newline="", encoding="utf-8") as fh:
            fh.write(text)

    def remove(self, path):
        try:
            os.remove(long(path))
        except FileNotFoundError:
            pass


class FakeDoer(Doer):
    """Test double. Records the calls, touches nothing."""

    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail

    def _did(self, *call):
        self.calls.append(call)
        if self.fail == call[0]:
            raise OSError("no")

    def mkdir(self, path):
        self._did("mkdir", str(path))

    def copy(self, src, dest):
        self._did("copy", str(src), str(dest))

    def write(self, path, text):
        self._did("write", str(path), text)

    def remove(self, path):
        self._did("remove", str(path))


# ------------------------------------------------------------------ the declared header
#: Every column this writer can produce, in a fixed order. DECLARED, not derived: the header of a
#: table must not depend on which keys the first row happened to carry. Columns with nothing in
#: them are still written, because a header that appears and disappears between runs is the defect
#: this replaces, and a reader diffing two runs of the same step should see the same columns.
TABLE_FIELDS = (
    "rank", "target", "run_id", "backbone", "design", "sequence",
    "global_score", "seq_recovery", "ala_pct",
    "hotspot_dist", "all_hotspots_pass",
    "iptm", "ptm", "plddt", "ipsae", "ipsae_d0chn", "pdockq", "ranking_score",
    "rama_favored_pct", "rama_outlier_pct",
    "rmsd_a", "monomer_rama_outlier_pct", "rmsd_source",
    "status", "why", "file",
)


#: Which columns become one per label in an OUTPUT header. Narrower than `metrics.PER_TARGET`,
#: which says what `per_target` may READ, and the difference is not an oversight. A measured metric
#: belongs to one target, so `iptm` has to split. A verdict does not: the real dual table carries
#: ONE `Combined_Status` because the AND-gate's answer is about the binder, not about a side, and
#: splitting it would leave no column holding the thing the gate decided. `file` is both: the bare
#: one names the row's structure and `file_<label>` names each side's, which is exactly the header
#: `scripts/combine_targets.py` has written all along.
EXPAND = ("iptm", "ptm", "plddt", "ipsae", "ipsae_d0chn", "pdockq", "ranking_score",
          "rama_favored_pct", "rama_outlier_pct", "hotspot_dist")


def table_fields(labels=(), fields=TABLE_FIELDS):
    """The header, with each measured metric expanded once per label and in label order.

    `<metric>_<label>`, which is the direction `bd_core/scripts/combine_targets.py` already writes
    and `harvest.columns` already builds. Step 1 read BOTH orders on purpose and left the choice to
    whoever wrote first; this is that writer, so the choice is made here and in one place.
    """
    labels = tuple(labels)
    out = []
    for f in fields:
        if labels and f in EXPAND:
            out.extend("%s_%s" % (f, lab) for lab in labels)
        elif labels and f == "file":
            out.append(f)
            out.extend("file_%s" % lab for lab in labels)
        else:
            out.append(f)
    return tuple(out)


def _out(value):
    """One cell on the way out. None is empty, a float keeps its own repr, everything else is str."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        return repr(round(value, 6)) if value != int(value) else str(int(value))
    return str(value)


def table_text(rows, fields):
    """The CSV text for `rows` under exactly the columns `fields` names.

    Written by hand rather than through csv.DictWriter for one reason: DictWriter with
    `newline=""` emits \\r\\n on every platform, so the file this lab's own ranked table is written
    with is CRLF while every other file the kit writes is LF. One line ending, everywhere.
    A value containing a comma, a quote or a newline is quoted the same way csv does.
    """
    fields = tuple(fields)
    lines = [",".join(_quote(f) for f in fields)]
    for row in rows:
        lines.append(",".join(_quote(_out(_pick(row, f))) for f in fields))
    return "\n".join(lines) + "\n"


def _quote(cell):
    s = str(cell)
    if any(c in s for c in (',', '"', "\n", "\r")):
        return '"' + s.replace('"', '""') + '"'
    return s


def _pick(row, field):
    """`row[field]`, also finding a per-target value that `metrics.per_target` moved into `targets`."""
    if field in row:
        return row[field]
    targets = row.get("targets")
    if isinstance(targets, dict):
        for lab, vals in targets.items():
            suffix = "_" + str(lab).lower()
            if field.lower().endswith(suffix) and isinstance(vals, dict):
                return vals.get(field[: -len(suffix)])
    return None


# ------------------------------------------------------------------ the trees this lab builds
class Tree(object):
    """Where one step's files go, and under what names.

    Two layouts, and the difference is scientific rather than cosmetic even though both are called
    "per target":

      "folders"  one directory per target, one file per row. bd_funnel's, where the target
                 PARTITIONS the rows: a binder is designed against TIAM1 or against GEFH1.
      "flat"     one directory, one file per row PER LABEL. bd_dualgate's, where the target
                 MULTIPLIES the rows: one cross-reactive binder has a TIAM1 structure and a LOV2
                 structure, and separating them into folders would split one binder in two.

    `renumber` is the second thing the two disagree on, and it shows in the folder: bd_funnel
    renumbers a shortlist 1..N of its own, bd_dualgate keeps the rank the source table gave, so its
    TOP_BINDERS reads rank001, rank004, rank007 with gaps. Both are defensible, which is why it is
    a field here instead of whichever script got copied: renumbering makes a folder that reads as
    its own ranking, keeping the source rank makes every file traceable to the row it came from.

    `stem` is the third, and it follows from what one file in the tree IS. bd_funnel keeps one
    winner per physical backbone, so the backbone names the file. bd_dualgate keeps one file per
    accepted sequence, so the design id does; naming those by backbone would collide between two
    sequences designed on the same one, which is precisely what the funnel's tree collapses and
    the dual tree does not.

    One file's name in a tree is `<prefix><rank>_<stem>[_<label>]<suffix>`, and EVERY piece of
    that varied between the two pipelines: bd_funnel writes `01_RFD_7.cif` and bd_dualgate writes
    `rank001_bulk29_l57_s272703_seq1_primary.cif`. None of the differences is wrong and none was
    written down, which is the argument for a convention held as data rather than as a format
    string in six scripts.
    """

    __slots__ = ("folder", "table", "layout", "suffix", "min_width", "renumber", "stem", "prefix",
                 "note")

    def __init__(self, folder, table, layout="folders", suffix=".cif", min_width=2,
                 renumber=True, stem="backbone", prefix="", note=""):
        if layout not in ("folders", "flat"):
            raise ValueError("layout is 'folders' or 'flat', not %r" % (layout,))
        if stem not in ("backbone", "design"):
            raise ValueError("stem is 'backbone' or 'design', not %r" % (stem,))
        self.folder = folder
        self.table = table
        self.layout = layout
        self.suffix = suffix
        self.min_width = min_width
        self.renumber = renumber
        self.stem = stem
        self.prefix = prefix
        self.note = note

    def file_name(self, number, stem, total=1, label=None):
        """`<prefix><rank>_<stem>[_<label>]<suffix>`, the one place this convention is spelled.

        Used to WRITE a tree and to find the file a row came from in the tree that wrote it. Those
        were separate expressions before, in different scripts, and a shortlist that looked for its
        own input under the wrong name reported a missing structure.
        """
        from . import harvest as _h
        rank = self.prefix + _h.rank_prefix(number, total, self.min_width)
        if label is None:
            return "%s_%s%s" % (rank, stem, self.suffix)
        return "%s_%s_%s%s" % (rank, stem, label, self.suffix)


#: One entry per output tree this lab actually builds. `prune` is deliberately absent: it has no
#: tree of its own because it edits `best_binders` in place, which is why it is the destructive one.
TREES = {
    "best_binders": Tree("BEST_BINDERS_RANKED", "ranked_binders.csv",
                         note="one winner per physical backbone, across every downloaded run"),
    "dual_ranked": Tree("BEST_BINDERS_RANKED", "ranked_binders.csv", layout="flat", min_width=3,
                        renumber=False, stem="design", prefix="rank",
                        note="dual-target: every accepted sequence, both structures, by weakest link"),
    "low_ala": Tree("LOW_ALA_BINDERS", "low_ala_binders.csv",
                    note="alanine content only"),
    "zero_rama": Tree("ZERO_RAMA_BINDERS", "zero_rama_binders.csv",
                      note="no Ramachandran outlier at all"),
    "top_binders": Tree("TOP_BINDERS", "top_binders.csv",
                        note="the combined shortlist: alanine, Ramachandran and monomer RMSD"),
    "dual_shortlist": Tree("TOP_BINDERS", "top_binders.csv", layout="flat", min_width=3,
                           renumber=False, stem="design", prefix="rank",
                           note="dual-target: both structures of each binder that clears both"),
}


#: Which tree a shortlist reads. Measured, not assumed: all three bd_funnel shortlists read the
#: SAME `BEST_BINDERS_RANKED/ranked_binders.csv`, and bd_dualgate's reads its own ranker's.
#: It matters because the two rankers' tables differ in a way that is easy to miss: the funnel's
#: carries a `file` column naming each structure, and the dual one does NOT. There the name is a
#: convention (`rank003_<design>_<label>.cif`), so a shortlist can only find its input by asking
#: the tree that wrote it, which is what `Tree.file_name` is for.
SOURCE_OF = {
    "low_ala": "best_binders",
    "zero_rama": "best_binders",
    "top_binders": "best_binders",
    "dual_shortlist": "dual_ranked",
}


def tree(name):
    if name not in TREES:
        raise KeyError("no tree named %r; known: %s" % (name, ", ".join(sorted(TREES))))
    return TREES[name]


# ------------------------------------------------------------------ the plan
class Plan(object):
    """What would happen. Holds no file handle and has done nothing."""

    __slots__ = ("step", "root", "actions", "rows", "fields", "problems", "kept_files")

    def __init__(self, step, root, actions, rows, fields, problems, kept_files):
        self.step = step
        self.root = str(root)
        self.actions = list(actions)
        self.rows = list(rows)
        self.fields = tuple(fields)
        self.problems = list(problems)
        self.kept_files = list(kept_files)

    @property
    def copies(self):
        return [a for a in self.actions if a.kind == "copy"]

    @property
    def removals(self):
        return [a for a in self.actions if a.kind == "remove"]

    @property
    def bytes(self):
        return sum(a.bytes for a in self.actions if a.kind == "copy")

    def summary(self):
        return {"step": self.step, "root": self.root, "rows": len(self.rows),
                "copy": len(self.copies), "remove": len(self.removals),
                "bytes": self.bytes, "problems": len(self.problems),
                "destructive": bool(self.removals)}

    def lines(self):
        """The whole plan as text, removals first: they are what needs looking at."""
        out = ["%s -> %s" % (self.step, self.root)]
        for a in self.removals:
            out.append("  " + a.line())
        for a in self.actions:
            if a.kind != "remove":
                out.append("  " + a.line())
        for p in self.problems:
            out.append("  problem: " + p)
        s = self.summary()
        out.append("  %d row(s), %d copy, %d remove, %.1f MB"
                   % (s["rows"], s["copy"], s["remove"], s["bytes"] / 1048576.0))
        return out


def _size(path):
    try:
        return os.path.getsize(long(path))
    except OSError:
        return None


def read_manifest(root):
    """What the last run of this step wrote into `root`. An unreadable or absent one is empty.

    Empty means "this step claims nothing here", so the first plan against a folder removes
    nothing, which is the safe direction: files it did not write are not its to delete.
    """
    try:
        with open(long(os.path.join(str(root), MANIFEST)), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    files = data.get("files") if isinstance(data, dict) else None
    return [str(f) for f in files] if isinstance(files, list) else []


def manifest_text(step, files):
    return json.dumps({"step": step, "files": sorted(files),
                       "note": "written by plain/local.py; the files THIS step owns in this folder, "
                               "and the only ones a later run of it may remove"},
                      indent=1, sort_keys=True) + "\n"


def plan_tree(rows, name, source, out_base, group_by="target", labels=(),
              fields=harvest.DEFAULT_FIELDS, mode="min", columns=None, source_tree=None):
    """Build `TREES[name]` from `rows`: the ranked, per-target folder of structures plus its table.

    `source` is the directory the rows' structures are in now, `out_base` the parent the tree's own
    folder is created in. The ranking is done HERE, with `harvest.rank_within`, rather than taken
    from the caller: the rank is what names the file, and a rank computed in one place and a name
    built in another are two things that can disagree.

    `source_tree` names the tree `source` holds, for a table that does not carry a `file` column.
    bd_funnel's ranked table names every structure and bd_dualgate's does not, so there the name is
    the convention its ranker wrote with, and the only honest way to find it is to ask that tree.
    It defaults to `SOURCE_OF[name]` and may be passed False to insist on the column.

    A row whose structure is missing is a PROBLEM, not an exception and not a silent skip. The
    originals' `if src.exists()` left a shortlist whose table lists a binder the folder does not
    have; here the row stays out of the table and the reason is in `plan.problems`.
    """
    spec = tree(name)
    if source_tree is None:
        source_tree = SOURCE_OF.get(name)
    from_tree = tree(source_tree) if source_tree else None
    root = os.path.join(str(out_base), spec.folder)
    labels = tuple(labels)
    cols = tuple(columns) if columns else table_fields(labels)

    # The rank the SOURCE table gave, kept before ranking overwrites it: a tree with
    # `renumber=False` names its files by that one, and the two are not the same number.
    rows = [dict(r, source_rank=r.get("rank")) for r in rows]
    grouped = harvest.rank_within(rows, group_by, fields=fields, labels=labels, mode=mode)
    actions, table, problems, written = [], [], [], []
    seen_dirs = set()

    for group, members in grouped.items():
        if spec.layout == "folders":
            group_dir = os.path.join(root, str(group))
            rel_prefix = str(group) + "/"
        else:
            group_dir, rel_prefix = root, ""
        for row in members:
            number = row.get("rank") if spec.renumber else row.get("source_rank")
            if number is None:
                problems.append("%s: no rank to name the file with"
                                % (row.get("design") or row.get("backbone") or "a row"))
                continue
            stem = row.get(spec.stem) or row.get("design") or row.get("backbone")
            if not stem:
                problems.append("a row has neither a %s nor a design id to name a file with"
                                % spec.stem)
                continue
            placed = {}
            for lab in (labels if spec.layout == "flat" else (None,)):
                src_rel = _source_file(row, lab)
                if not src_rel and from_tree is not None and row.get("source_rank") is not None:
                    src_rel = from_tree.file_name(row["source_rank"],
                                                  row.get(from_tree.stem) or stem,
                                                  total=len(members),
                                                  label=lab if from_tree.layout == "flat" else None)
                if not src_rel:
                    problems.append("%s: no structure named for %s, and nothing to derive it from"
                                    % (stem, lab or "it"))
                    continue
                src = _under(source, src_rel)
                if src is None:
                    problems.append("%s: %r points outside %s" % (stem, src_rel, source))
                    continue
                nbytes = _size(src)
                if nbytes is None:
                    problems.append("%s: %s is not on this machine" % (stem, src_rel))
                    continue
                name_out = spec.file_name(number, stem, total=len(members), label=lab)
                dest = _under(root, rel_prefix + name_out)
                if dest is None:
                    problems.append("%s: %r would land outside the tree" % (stem, name_out))
                    continue
                if group_dir not in seen_dirs:
                    seen_dirs.add(group_dir)
                    actions.append(Action("mkdir", group_dir))
                actions.append(Action("copy", dest, src=src, bytes=nbytes))
                written.append(rel_prefix + name_out)
                placed[lab] = rel_prefix + name_out
            if not placed:
                # Not in the folder, so not in the table either. The originals' `if src.exists()`
                # left a shortlist whose CSV lists a binder the folder does not have, and that CSV
                # is what the next step reads.
                continue
            out_row = dict(row)
            out_row.pop("source_rank", None)
            if spec.layout == "flat":
                for lab, rel in placed.items():
                    out_row["file_%s" % lab] = rel
                out_row["file"] = sorted(placed.values())[0]
            else:
                out_row["file"] = placed[None]
            table.append(out_row)

    table_path = _under(root, spec.table)
    actions.append(Action("write", table_path, text=table_text(table, cols)))
    written.append(spec.table)

    stale = [f for f in read_manifest(root) if f not in set(written)]
    for f in sorted(stale):
        p = _under(root, f)
        if p is None:
            problems.append("manifest lists %r, which is not inside the tree; left alone" % f)
            continue
        actions.insert(0, Action("remove", p, why="this step wrote it last time and no longer does"))

    actions.append(Action("write", os.path.join(root, MANIFEST), text=manifest_text(name, written)))
    return Plan(name, root, actions, table, cols, problems, written)


def _source_file(row, label=None):
    """Where this row's structure is now, for `label` if the table has one file per target."""
    if label is None:
        return row.get("file")
    targets = row.get("targets") or {}
    per = targets.get(label) if isinstance(targets, dict) else None
    if isinstance(per, dict) and per.get("file"):
        return per["file"]
    return row.get("file_%s" % label) or row.get("%s_file" % label)


def plan_prune(dropped, root, kept=(), table=None, columns=None, labels=()):
    """Remove the structures of `dropped` from the tree at `root`, and rewrite its table as `kept`.

    The one destructive step in the set, and the three things that make it safe are all here rather
    than in the caller: every path comes from a row of the table it was handed, each is resolved
    under `root` and refused if it escapes, and `apply` will not run a plan with removals unless it
    is told to. The manifest is NOT consulted: a prune removes what the table says failed, which is
    by definition a file this step's own ranker put there.

    `table` defaults to the tree's own `ranked_binders.csv`, because pruning in place means the
    table and the folder have to stop disagreeing in the same breath.
    """
    cols = tuple(columns) if columns else table_fields(tuple(labels))
    actions, problems, removed = [], [], []
    for row in dropped:
        rel = row.get("file")
        if not rel:
            problems.append("%s: no file named, so nothing to remove"
                            % (row.get("design") or row.get("backbone") or "a row"))
            continue
        p = _under(root, rel)
        if p is None:
            problems.append("%r points outside %s; left alone" % (rel, root))
            continue
        actions.append(Action("remove", p, why=row.get("dropped_by") or "failed the cut"))
        removed.append(rel)
    kept = list(kept)
    name = table or TREES["best_binders"].table
    actions.append(Action("write", _under(root, name), text=table_text(kept, cols)))
    return Plan("prune", root, actions, kept, cols, problems, [])


# ------------------------------------------------------------------ doing it
class LocalError(Exception):
    pass


def apply(plan, doer=None, confirm=False, free_margin=FREE_MARGIN):
    """Carry out `plan`. Returns what was done.

    `confirm` is required when the plan removes anything, and it is the caller passing on an
    explicit yes rather than a default: nothing in this module decides on its own that a file may
    go. A plan with no removals runs without it, because copying into a folder this step owns is
    not a decision anybody needs to be asked about twice.

    Space is checked before the first byte, not after the last: a half-written tree whose table
    lists twenty binders and whose folder holds nine is worse than a refusal.
    """
    doer = doer or FileDoer()
    if plan.removals and not confirm:
        raise LocalError("this plan removes %d file(s); pass confirm=True to let it"
                         % len(plan.removals))
    need = plan.bytes
    if need:
        free = _free(plan.root)
        if free is not None and free < need + free_margin:
            raise LocalError("%.1f MB to copy and %.1f MB free: not enough room"
                             % (need / 1048576.0, free / 1048576.0))
    done = {"mkdir": 0, "copy": 0, "write": 0, "remove": 0}
    # The manifest is written last on purpose: see MANIFEST.
    ordered = [a for a in plan.actions if not str(a.dest).endswith(MANIFEST)]
    ordered += [a for a in plan.actions if str(a.dest).endswith(MANIFEST)]
    for a in ordered:
        if a.kind == "mkdir":
            doer.mkdir(a.dest)
        elif a.kind == "copy":
            doer.mkdir(os.path.dirname(a.dest))
            doer.copy(a.src, a.dest)
        elif a.kind == "write":
            doer.mkdir(os.path.dirname(a.dest))
            doer.write(a.dest, a.text)
        else:
            doer.remove(a.dest)
        done[a.kind] += 1
    return {"step": plan.step, "root": plan.root, "did": done, "bytes": plan.bytes,
            "problems": list(plan.problems)}


def _free(path):
    """Free bytes on the volume `path` is on, walking up to the nearest folder that exists."""
    p = os.path.abspath(str(path))
    while True:
        try:
            return shutil.disk_usage(p).free
        except OSError:
            parent = os.path.dirname(p)
            if parent == p:
                return None
            p = parent


def harvest_tree(path, name, out_base=None, labels=(), spec=None, fields=harvest.DEFAULT_FIELDS,
                 mode="min", group_by="target", passing=None):
    """Read a metrics table, rank it, cut it, and plan the tree. Still nothing written.

    The whole local pipeline in one call, for a front door that wants one line, and it is only a
    composition: `metrics.read`, `harvest.rank`, `shortlist.apply`, `plan_tree`. Returns
    `(plan, dropped)` so the caller can show why each binder is not in the folder.
    """
    from . import shortlist as sl

    path = Path(path)
    rows = metrics.read(path)
    if labels:
        rows = metrics.per_target(rows, tuple(labels))
    rows = harvest.rank(rows, fields=fields, labels=tuple(labels), mode=mode, passing=passing)
    dropped = []
    if spec:
        rows = sl.with_ala_pct(rows)
        rows, dropped = sl.apply(rows, spec, labels=tuple(labels))
    base = out_base if out_base is not None else path.parent.parent
    plan = plan_tree(rows, name, path.parent, base, group_by=group_by, labels=tuple(labels),
                     fields=fields, mode=mode)
    return plan, dropped

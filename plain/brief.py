"""The design brief: say what you want once, and let each generator be told it in its own spelling.

The problem this solves. Four tools in this kit generate binder backbones against a target, and all
four are given the same four facts: which structure, which part of it, which residues the binder
should touch, and how long the binder should be. Every one of them spells those facts differently,
and none of them complains about a spelling it does not understand:

    rfd1        contigs   "[A310-503/0 60-100]"        hotspots "[A384,A408]"
    rfd3        a JSON spec with  "contig": "A310-503,/0,60-100"  and  select_hotspots {"A384": "CB"}
    rfd4        chain "A" + residues "310-503" + binder_len "60-100" + hotspots "A384,A408"
    bindcraft   a JSON settings file with  chains "A", lengths [60, 100], hotspots "384,408"

Note bindcraft's hotspots carry no chain letter and rfd4's carry no brackets. Writing `[A384]` into
bindcraft's field does not fail: it runs, finds no such residue, and designs against the whole
surface. That silent class of mistake is the reason this module exists, and it is why every
translation here is explicit per tool and never guessed from a pattern.

What it does NOT do. It fills parameters in; it does not own them. `apply()` returns the values and
a note for each one saying what it wrote and why, the form shows them, and anything the person edits
afterwards wins. A brief is a starting point, not a lock.

Two tools generate a FILE rather than parameters (rfd3's spec, bindcraft's settings). Those are
written into a staging directory and the resulting local path is put in the file parameter, so the
existing upload path carries them to the cluster with no new mechanism. The formats are copied from
inputs this kit has actually run (`tests/rfd3_smoke_spec.json`, `tests/bindcraft_fresh.json` in the
toolbox this was split from), not from documentation.

Stdlib only.
"""
import re
from pathlib import Path

from .schema import P

#: Tools a brief can fill in. Everything else is left alone, with a reason (see `UNSUPPORTED`).
TOOLS = ("rfd1", "rfd3", "rfd4", "bindcraft", "bindcraft2")

#: Why the other generators are not driven from a brief. Shown in the UI rather than hidden, because
#: "this tool ignored your brief" has to be visible BEFORE a job runs for 16 hours.
UNSUPPORTED = {
    "mosaic": "mosaic runs a Python script you write, so the target and the length live in that "
              "script, not in parameters this can fill.",
    "colabdesign": "colabdesign runs a Python script you write, same as mosaic.",
    "boltzgen": "boltzgen takes its own YAML spec. This kit has no verified binder spec for it yet, "
                "and writing one from the documentation would be a guess.",
    "rfdesign": "rfdesign takes a contig string in its own dialect, which this kit has only ever "
                "run from the examples shipped with it.",
    "evopro": "evopro is given a whole working directory, which it reads several files out of.",
}

FIELDS = {
    "target": P("file", "The target structure, PDB or CIF. A local file is uploaded; an absolute "
                "cluster path is used where it is.", required=True, upload=True, role="structure"),
    "target_chain": P("str", "Which chain of it is the target.", default="A", role="chain"),
    "target_range": P("str", "The part of that chain to design against, in the file's own "
                      "numbering. Empty means the whole chain.", placeholder="310-503",
                      role="resrange"),
    "hotspots": P("str", "Residues the binder should touch, in the file's own numbering. Written "
                  "with the chain letter here; each tool is given its own spelling.",
                  placeholder="A384,A408", role="hotspots"),
    "binder_len": P("range", "How long the binder should be, as a range.", default="60-100"),
    "num_designs": P("int", "How many backbones to generate.", default=8, min=1, max=10000),
    "binder_name": P("str", "A short name for this design job. Used where a tool insists on one.",
                     default="binder", tier="advanced"),
}

_HOT = re.compile(r"^\s*([A-Za-z]?)\s*(\d+)\s*$")
_RANGE = re.compile(r"^\s*(\d+)\s*-\s*(\d+)\s*$")
_NAME_OK = re.compile(r"[^A-Za-z0-9]")


def _problem(param, message, severity="error"):
    return {"param": param, "code": "brief", "message": message, "severity": severity}


def parse_hotspots(text, default_chain="A"):
    """"A384, 408" -> [("A", 384), ("A", 408)]. A bare number takes the target chain."""
    out = []
    for piece in (text or "").replace(";", ",").split(","):
        if not piece.strip():
            continue
        m = _HOT.match(piece)
        if not m:
            raise ValueError("%r is not a residue; write them like A384,A408" % piece.strip())
        out.append(((m.group(1) or default_chain).upper(), int(m.group(2))))
    return out


def parse_span(text, what="range"):
    """"310-503" -> (310, 503). A single number is a span of one."""
    s = (text or "").strip()
    if not s:
        return None
    m = _RANGE.match(s)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        if lo > hi:
            raise ValueError("%s %r runs backwards" % (what, s))
        return lo, hi
    if s.isdigit():
        return int(s), int(s)
    raise ValueError("%s %r is not a range; write it like 60-100" % (what, s))


def validate(brief):
    """Problems in the brief itself, in the same shape `plain/validate.py` returns, so the form shows
    them the same way. Returns [] when the brief is usable."""
    out = []
    b = brief or {}
    if not str(b.get("target") or "").strip():
        out.append(_problem("target", "a brief needs a target structure"))
    chain = str(b.get("target_chain") or "A").strip()
    if not re.match(r"^[A-Za-z0-9]$", chain):
        out.append(_problem("target_chain", "a chain is one letter or digit, got %r" % chain))
    for field, what in (("target_range", "target range"), ("binder_len", "binder length")):
        try:
            parse_span(b.get(field), what)
        except ValueError as exc:
            out.append(_problem(field, str(exc)))
    hs = []
    try:
        hs = parse_hotspots(b.get("hotspots"), chain)
    except ValueError as exc:
        out.append(_problem("hotspots", str(exc)))
    try:
        n = int(b.get("num_designs") or FIELDS["num_designs"]["default"])
        if n < 1:
            out.append(_problem("num_designs", "ask for at least one design"))
    except (TypeError, ValueError):
        out.append(_problem("num_designs", "how many designs is a whole number"))
    span = None
    try:
        span = parse_span(b.get("target_range"), "target range")
    except ValueError:
        pass
    if span and hs:
        outside = ["%s%d" % h for h in hs if not (span[0] <= h[1] <= span[1])]
        if outside:
            out.append(_problem("hotspots", "%s %s outside the target range %d-%d, so the generator "
                                "will not see %s" % (", ".join(outside),
                                                     "is" if len(outside) == 1 else "are",
                                                     span[0], span[1],
                                                     "it" if len(outside) == 1 else "them"),
                                severity="warning"))
    off_chain = sorted(set(c for c, _n in hs if c != chain.upper()))
    if off_chain:
        out.append(_problem("hotspots", "hotspot chain %s is not the target chain %s"
                            % ("/".join(off_chain), chain.upper()), severity="warning"))
    return out


def _values(brief):
    """The brief, normalised: everything parsed once, defaults applied."""
    b = dict(brief or {})
    chain = (str(b.get("target_chain") or "A").strip() or "A").upper()
    length = parse_span(b.get("binder_len") or FIELDS["binder_len"]["default"], "binder length")
    span = parse_span(b.get("target_range"), "target range")
    hots = parse_hotspots(b.get("hotspots"), chain)
    n = int(b.get("num_designs") or FIELDS["num_designs"]["default"])
    name = _NAME_OK.sub("", str(b.get("binder_name") or "binder")) or "binder"
    return {"target": str(b.get("target") or "").strip(), "chain": chain, "span": span,
            "hotspots": hots, "length": length, "n": n, "name": name}


def target_tokens(v):
    """The target part of a contig, as rfd1 and rfd3 write it: `A310-503`, or `A` for a whole chain."""
    return "%s%d-%d" % (v["chain"], v["span"][0], v["span"][1]) if v["span"] else v["chain"]


def apply(brief, tool, staging=None):
    """What this brief means for `tool`.

    Returns (params, notes, problems). `params` are values for that tool's own parameters, `notes`
    say in words what was written where, and `problems` are the brief's own (an unusable brief gives
    no parameters at all rather than half of them).

    `staging` is a directory for the files some tools need instead of parameters. It is required for
    those tools and unused for the others, and nothing is ever written outside it.
    """
    problems = [p for p in validate(brief) if p["severity"] == "error"]
    if problems or tool not in TOOLS:
        return {}, [], problems
    v = _values(brief)
    lo, hi = v["length"]
    notes, params = [], {}

    def note(param, value, why):
        notes.append({"param": param, "value": value, "why": why})

    # Every parameter written here gets a note. Not for the prose: the note is what lets the form
    # show a filled box as ANSWERED, naming the brief field it came from, instead of asking the
    # same question a second time in a second spelling. Before this, 6 of the 17 parameters the
    # four generators get were noted and 11 arrived silently, `pdb` on all four included, so the
    # step form had no way to tell a brief-filled box from an empty one. A test derives this rule
    # from `params` rather than listing the keys, so a new field cannot arrive unnoted.
    if tool == "rfd1":
        params["pdb"] = v["target"]
        note("pdb", params["pdb"], _TARGET_WHY)
        params["contigs"] = "[%s/0 %d-%d]" % (target_tokens(v), lo, hi)
        note("contigs", params["contigs"], "rfd1 takes the target range and the binder length as one "
             "contig string, with /0 between the chains")
        if v["hotspots"]:
            params["hotspots"] = "[%s]" % ",".join("%s%d" % h for h in v["hotspots"])
            note("hotspots", params["hotspots"], "rfd1 spells hotspots inside brackets")
        params["num_designs"] = str(v["n"])
        note("num_designs", params["num_designs"], "how many backbones you asked for")

    elif tool == "rfd3":
        params["pdb"] = v["target"]
        note("pdb", params["pdb"], _TARGET_WHY)
        params["n_batches"] = str(v["n"])
        note("n_batches", params["n_batches"], "rfd3 writes one structure per batch, so this is how "
             "many designs you asked for")
        params["spec"] = _write(staging, "rfd3_spec_%s.json" % v["name"], _rfd3_spec(v))
        note("spec", params["spec"], "rfd3 is driven by a JSON spec, not by parameters: the contig "
             "%s and the hotspots are written into it" % _rfd3_contig(v))

    elif tool == "rfd4":
        params["mode"] = "generate"
        note("mode", params["mode"], "a brief describes a binder to generate")
        params["target"] = v["target"]
        note("target", params["target"], _TARGET_WHY)
        params["chain"] = v["chain"]
        note("chain", params["chain"], "rfd4 takes the chain on its own")
        if v["span"]:
            params["residues"] = "%d-%d" % v["span"]
            note("residues", params["residues"], "rfd4 takes the chain and the range apart, and the "
                 "range carries no chain letter")
        params["binder_len"] = "%d-%d" % (lo, hi)
        note("binder_len", params["binder_len"], "the binder length, as rfd4 spells a range")
        if v["hotspots"]:
            params["hotspots"] = ",".join("%s%d" % h for h in v["hotspots"])
            note("hotspots", params["hotspots"], "rfd4 spells hotspots without brackets")
        params["num_replicates"] = str(v["n"])
        note("num_replicates", params["num_replicates"], "rfd4 calls one design a replicate")
        params["name"] = v["name"]
        note("name", params["name"], "the design name, which rfd4 uses in its output paths")

    elif tool == "bindcraft":
        # BindCraft reads the target from INSIDE its settings file, which is uploaded as one opaque
        # file. That used to mean a local target was written into the settings as a path that does
        # not exist on the cluster, so a local file was REFUSED here: the only generator a brief
        # could not drive from a file on this machine, or from a fetched accession. The adapter now
        # repoints `starting_pdb` at the uploaded copy, the way it already did for rfd3's spec, so
        # the target travels as an ordinary file parameter and both kinds of path work.
        params["pdb"] = v["target"]
        note("pdb", params["pdb"], "bindcraft reads the target from inside its settings, so the "
             "uploaded copy's path is written into starting_pdb inside the job, in the script you "
             "review. An absolute cluster path is left exactly as it is")
        params["settings"] = _write(staging, "bindcraft_%s.json" % v["name"], _bindcraft_settings(v))
        note("settings", params["settings"], "bindcraft reads one settings file: the target, the "
             "hotspots as bare numbers (no chain letter, which is how it spells them), the length "
             "range and how many designs to accept")

    elif tool == "bindcraft2":
        # BC2's campaign format was listed as "not wired here" until the shape was read off a
        # campaign this lab actually ran on the cluster, rather than off documentation. BC2 takes
        # SEVERAL targets; a brief describes one, so the campaign is written with exactly one, which
        # is also the only case the adapter will repoint an uploaded structure into.
        params["pdb"] = v["target"]
        note("pdb", params["pdb"], "bindcraft2 reads its targets from inside the campaign JSON, so "
             "the uploaded copy's path is written into targets[0].target_path inside the job, in "
             "the script you review")
        params["config"] = _write(staging, "bc2_%s.json" % v["name"], _bc2_campaign(v))
        note("config", params["config"], "bindcraft2 is driven by a campaign JSON: one target, the "
             "hotspots with their chain letter (BC2 spells them that way and bindcraft does not), "
             "the length range and the acceptance gates")
    return params, notes, []


#: Said the same way on every generator, because it IS the same fact and the same mechanism.
_TARGET_WHY = ("the target structure. A local file or one fetched by accession is uploaded into the "
               "run's own inputs/ and the path is rewritten to the uploaded copy; an absolute "
               "cluster path is left exactly as it is")


def _rfd3_contig(v):
    return "%s,/0,%d-%d" % (target_tokens(v), v["length"][0], v["length"][1])


# The three config files a brief writes are DECLARED in `plain/configs.py`, field by field, and
# built there. These are thin shims, and that is the point: the same builder serves the brief and
# the console's config form, so the two cannot drift into writing two dialects of one format. The
# import is inside the functions because `configs` imports this module for its parsers, and a
# function-level import says which way the dependency really runs.

def _rfd3_spec(v):
    from . import configs
    return configs.text_from_facts("rfd3", "spec", v)


def _bindcraft_settings(v):
    from . import configs
    return configs.text_from_facts("bindcraft", "settings", v)


def _bc2_campaign(v):
    from . import configs
    return configs.text_from_facts("bindcraft2", "config", v)


def _write(staging, name, text):
    if not staging:
        raise ValueError("this tool is driven by a file, so a staging directory is required")
    d = Path(staging)
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(text, encoding="utf-8")
    return str(p.resolve())


def fill_profile_paths(params, prof):
    """`{runs_base}` inside a generated file, resolved once the profile is known.

    Only bindcraft needs it: its settings carry an absolute cluster directory, and a brief is written
    before anyone knows which profile will run it.
    """
    base = prof["runs"]["base_dir"].rstrip("/")
    for key, value in list(params.items()):
        p = Path(str(value))
        if p.is_file() and p.suffix == ".json":
            text = p.read_text(encoding="utf-8")
            if "{runs_base}" in text:
                p.write_text(text.replace("{runs_base}", base), encoding="utf-8")
    return params

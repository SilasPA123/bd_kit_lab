"""The settings inside a tool's config file, asked as a form instead of handed over as a file.

The problem this solves. 14 of the 52 file parameters in this kit are not DATA, they are
CONFIGURATION: a file whose whole content is settings. The console asked for a path, which means
the person had to already own a correct file, in that tool's own syntax, before the form was any
use. Measured: `bindcraft` exposes ONE typed parameter (`script`) and four files, and its
`advanced_ctrl.json` has 68 keys, 67 of them scalars. That is not a tool with a form, it is a form
hidden inside a file.

Two stores, and NEITHER of them belongs to a tool
------------------------------------------------
This is the shape, and it is the reason this module exists rather than a per-tool form:

    the facts     target, chain, range, hotspots, length, how many, a name
                  -> `plain/brief.py`. ONE value, N spellings, translated per tool.
    the settings  is_non_loopy, max_trajectories, min_iptm_final, the 68 advanced keys
                  -> a flat dict keyed by the field's OWN name, shared across tools.

So changing the generator does not throw away what was typed. A field is either a fact or a
setting and never both: `fields()` marks the fact-derived ones with `brief`, saying in words which
facts write them, and `settings_fields()` returns only the others.

The settings store is shared BY NAME, which is only safe under one rule: **the same field name in
two tools means the same thing.** `tests/unit/test_configs.py` fails if two tools declare one name
with different types or different help. Where two tools spell the same fact differently (bindcraft
writes a hotspot as `384`, rfd3 as `A384` with its CB atom) that is a FACT, it lives in the brief,
and it is translated on the way out. It is never shared raw, because a raw copy between those two
fields is precisely the mistake that runs perfectly and designs against the whole surface.

Declared and derived
--------------------
Three files are DECLARED here, field by field, because their format is known from a file this lab
has actually run: rfd3's spec, bindcraft's settings, bindcraft2's campaign. Two of those three were
already being written by `brief.py`; those builders MOVED here and `brief.apply` now calls them, so
there is one builder per file and not two that can drift.

Everything else JSON-shaped is DERIVED: load the file you have, and every top-level key becomes a
typed field with its current value as the default. Nothing is guessed and nothing is lost, because
a value this cannot type (a list, a nested object) becomes a `raw` field holding its JSON.

`UNSUPPORTED` names the config files that get no form, with the reason. They are the YAML ones. This
kit has no YAML reader by design (`scripts/rfd4_make_spec.py` emits YAML by building lines), and a
half parser that mangles a hydra config with anchors and nested blocks would be worse than a text
box: it would produce a file that loads and means something else.

Stdlib only. Nothing here touches the cluster: building and saving write on THIS machine, the same
rule the file picker and the accession fetch follow.
"""
import json
import time
from pathlib import Path

from . import brief as brief_mod
from . import uploads
from .schema import P

#: Written into rfd3's spec, and rewritten by the adapter once the upload destination is known.
PLACEHOLDER = "PLACEHOLDER_REWRITTEN_BY_ADAPTER"

#: Config files this deliberately does NOT offer a form for, and why. Shown, never hidden: "this
#: file is still a file you supply" has to be visible in the form, not discovered by its absence.
UNSUPPORTED = {
    ("rfd4", "config"): "a full hydra experiment YAML. This kit has no YAML reader (the one spec it "
                        "writes is built line by line), and parsing a hydra config wrongly would "
                        "produce a file that loads and means something else.",
    ("rfd4_search", "config"): "the same hydra YAML as rfd4's, with a search block.",
    ("rfaa", "config"): "a hydra config as well, and the files it names must be absolute cluster "
                        "paths, so there is nothing local to build.",
    ("boltz", "data"): "Boltz's own YAML or FASTA input, which is the DESIGN rather than settings: "
                       "it names chains and sequences, not knobs.",
}


def _problem(param, code, message, severity="error"):
    """The shape `plain/validate.py` returns, so a form shows these the same way as the others."""
    return {"param": param, "code": code, "message": message, "severity": severity}


def _F(type, help, brief=None, **kw):
    """A config field. `brief` is prose naming which of the brief's facts writes it."""
    f = P(type, help, **kw)
    if brief:
        f["brief"] = brief
    return f


# --------------------------------------------------------------------------- coercion
# Every value arrives as a string, because it arrives from a form. The kit's own convention
# (`schema.defaults` stringifies, `validate` compares strings), kept here so one path serves both
# the form and the brief.

def _s(values, key, default=""):
    v = values.get(key)
    return default if v is None else str(v).strip()


def _as_bool(text):
    return str(text).strip().lower() in ("true", "1", "yes", "on")


def _as_int(text, field, problems, default=None):
    s = str(text).strip()
    if not s:
        return default
    try:
        return int(s)
    except ValueError:
        problems.append(_problem(field, "not_an_int", "%s is a whole number, got %r" % (field, s)))
        return default


def _as_float(text, field, problems, default=None):
    s = str(text).strip()
    if not s:
        return default
    try:
        return float(s)
    except ValueError:
        problems.append(_problem(field, "not_a_number", "%s is a number, got %r" % (field, s)))
        return default


def _as_pair(text, field, problems, default=None):
    """A `range` field, "60-100", as the two-element list these files want."""
    try:
        span = brief_mod.parse_span(text, field)
    except ValueError as exc:
        problems.append(_problem(field, "not_a_range", str(exc)))
        return default
    return [span[0], span[1]] if span else default


def _as_raw(text, field, problems, default=None):
    """A `raw` field holds JSON, so a list or a nested object survives a round trip untouched."""
    s = str(text).strip()
    if not s:
        return default
    try:
        return json.loads(s)
    except ValueError as exc:
        problems.append(_problem(field, "not_json", "%s holds JSON and this is not valid: %s"
                                 % (field, exc)))
        return default


# --------------------------------------------------------------------------- rfd3's spec

_RFD3_FIELDS = {
    "input": _F("file", "The structure the contig refers to. A brief leaves the placeholder here "
                "and gives the structure as the `pdb` parameter instead, which the job then writes "
                "over this, because the uploaded copy's path cannot be known before the upload. An "
                "absolute cluster path typed here is used as it is.", required=True, upload=True,
                role="structure", default=PLACEHOLDER,
                brief="the target, as a placeholder the job repoints at the uploaded copy"),
    "contig": _F("str", "The contig, in RFD3's own syntax: the target tokens, /0 for the chain "
                 "break, then the binder length.", required=True, placeholder="A310-503,/0,60-100",
                 brief="the target chain, the target range and the binder length"),
    "is_non_loopy": _F("bool", "Bias the sampler away from loopy backbones.", default="true"),
    "infer_ori_strategy": _F("choice", "How RFD3 orients the binder: towards the hotspots, or "
                             "towards the target's centre of mass.", default="hotspots",
                             choices=("hotspots", "com"),
                             brief="whether the brief names any hotspots"),
    "select_hotspots": _F("str", "Residues the binder should touch. Written with the chain letter; "
                          "each one is given RFD3's CB atom.", placeholder="A384,A408",
                          role="hotspots", syntax="plain",
                          brief="the hotspots"),
}


def _rfd3_from_brief(v):
    # `input` deliberately does NOT carry the brief's target. The structure travels as rfd3's `pdb`
    # parameter, gets uploaded, and the adapter writes the uploaded path over this key inside the
    # job. Writing the local path here instead would name a file the cluster does not have.
    return {"input": PLACEHOLDER,
            "contig": "%s,/0,%d-%d" % (brief_mod.target_tokens(v), v["length"][0], v["length"][1]),
            "infer_ori_strategy": "hotspots" if v["hotspots"] else "com",
            "select_hotspots": ",".join("%s%d" % h for h in v["hotspots"])}


def _rfd3_build(values, problems):
    """The format of `tests/rfd3_smoke_spec.json`, which is the one this kit has run.

    `input` is the placeholder on purpose: the rfd3 adapter rewrites it to the uploaded copy of the
    pdb, because the path on the cluster cannot be known before the upload happens.
    """
    spec = {"input": _s(values, "input") or PLACEHOLDER,
            "contig": _s(values, "contig"),
            "is_non_loopy": _as_bool(_s(values, "is_non_loopy", "true")),
            "infer_ori_strategy": _s(values, "infer_ori_strategy", "hotspots")}
    if not spec["contig"]:
        problems.append(_problem("contig", "missing", "an RFD3 spec needs a contig"))
    hots = _s(values, "select_hotspots")
    if hots:
        try:
            parsed = brief_mod.parse_hotspots(hots)
        except ValueError as exc:
            problems.append(_problem("select_hotspots", "config", str(exc)))
            parsed = []
        if parsed:
            # CB is what the runs this format came from used. Glycine has no CB and rfd3 falls back
            # on its own; this does not try to be cleverer than the input that is known to work.
            spec["select_hotspots"] = {"%s%d" % h: "CB" for h in parsed}
    return json.dumps({"spec_0": spec}, indent=2) + "\n"


def _rfd3_parse(text):
    """Back to field values, or None when this file holds more than these fields can say."""
    doc = json.loads(text)
    if set(doc) != {"spec_0"}:
        return None                        # several specs in one file: not a form, keep the file
    spec = doc["spec_0"]
    if not isinstance(spec, dict):
        return None
    known = {"input", "contig", "is_non_loopy", "infer_ori_strategy", "select_hotspots"}
    if set(spec) - known:
        return None                        # a key this form cannot carry: do not drop it silently
    hots = spec.get("select_hotspots") or {}
    if not isinstance(hots, dict) or any(a != "CB" for a in hots.values()):
        return None                        # an atom other than CB is a choice this form cannot make
    return {"input": str(spec.get("input") or PLACEHOLDER),
            "contig": str(spec.get("contig") or ""),
            "is_non_loopy": "true" if spec.get("is_non_loopy") else "false",
            "infer_ori_strategy": str(spec.get("infer_ori_strategy") or "hotspots"),
            "select_hotspots": ",".join(hots)}


# --------------------------------------------------------------------------- bindcraft's settings

_BC_FIELDS = {
    "design_path": _F("str", "Where BindCraft writes. It must be a fresh directory: BindCraft "
                      "counts the designs already there, and against a full one it prints "
                      "\"Target number of designs reached!\" and exits 0 having done nothing.",
                      required=True, brief="the design name, plus the time the file was built"),
    "binder_name": _F("str", "Name BindCraft gives the designs.", required=True,
                      brief="the design name"),
    "starting_pdb": _F("file", "The target structure. A local file is uploaded and this path is "
                       "repointed at the uploaded copy inside the job, in the script you review.",
                       required=True, upload=True, role="structure", brief="the target"),
    "chains": _F("str", "Which chain of it is the target.", default="A", role="chain",
                 brief="the target chain"),
    "lengths": _F("range", "Binder length range.", default="60-100", brief="the binder length"),
    "number_of_final_designs": _F("int", "How many accepted designs to stop at.", default=8, min=1,
                                  brief="how many designs"),
    "target_hotspot_residues": _F("str", "Residues the binder should touch, as BARE NUMBERS: "
                                  "BindCraft spells them with no chain letter, and `A384` here "
                                  "runs and matches nothing.", placeholder="384,408",
                                  role="hotspots", syntax="plain",
                                  brief="the hotspots, with the chain letter dropped"),
}


def fresh_design_path(name, base_dir=None):
    """A `design_path` with the time in it. Not cosmetic: see the field's own help."""
    return "%s/_bindcraft_%s_%s/" % ((base_dir or "{runs_base}").rstrip("/"),
                                     name or "binder", time.strftime("%Y%m%d_%H%M%S"))


def _bc_from_brief(v):
    return {"design_path": fresh_design_path(v["name"]),
            "binder_name": v["name"],
            "starting_pdb": v["target"],
            "chains": v["chain"],
            "lengths": "%d-%d" % (v["length"][0], v["length"][1]),
            "number_of_final_designs": str(v["n"]),
            "target_hotspot_residues": ",".join(str(n) for _c, n in v["hotspots"])}


def _bc_build(values, problems):
    """The format of `tests/bindcraft_fresh.json`."""
    out = {"design_path": _s(values, "design_path"),
           "binder_name": _s(values, "binder_name"),
           "starting_pdb": _s(values, "starting_pdb"),
           "chains": _s(values, "chains", "A"),
           "lengths": _as_pair(_s(values, "lengths", "60-100"), "lengths", problems, [60, 100]),
           "number_of_final_designs": _as_int(_s(values, "number_of_final_designs", "8"),
                                              "number_of_final_designs", problems, 8)}
    for key in ("design_path", "binder_name", "starting_pdb"):
        if not out[key]:
            problems.append(_problem(key, "missing", "bindcraft's settings need %s" % key))
    hots = _s(values, "target_hotspot_residues")
    if hots:
        out["target_hotspot_residues"] = hots
    return json.dumps(out, indent=4) + "\n"


def _bc_parse(text):
    doc = json.loads(text)
    if not isinstance(doc, dict) or set(doc) - set(_BC_FIELDS):
        return None
    lengths = doc.get("lengths") or [60, 100]
    if not (isinstance(lengths, list) and len(lengths) == 2):
        return None
    return {"design_path": str(doc.get("design_path") or ""),
            "binder_name": str(doc.get("binder_name") or ""),
            "starting_pdb": str(doc.get("starting_pdb") or ""),
            "chains": str(doc.get("chains") or "A"),
            "lengths": "%s-%s" % (lengths[0], lengths[1]),
            "number_of_final_designs": str(doc.get("number_of_final_designs") or 8),
            "target_hotspot_residues": str(doc.get("target_hotspot_residues") or "")}


# --------------------------------------------------------------------------- bindcraft2's campaign
# The format is read off `bd_dualgate/bc2_modal/bc2_tiam1_lov2_smoke.json`, a campaign this lab ran
# on the cluster, not off documentation. BC2 itself is on hold (0 accepted against BC1's ~15% in the
# same conditions); the format is still the one the console has to write.

_BC2_TARGET_FIELDS = {
    "name": _F("str", "A short name for this target, used in the output paths.", required=True),
    "target_path": _F("file", "The structure. A local file is uploaded and this path is repointed "
                      "at the uploaded copy inside the job, which the job refuses to do when the "
                      "campaign names more than one target.", required=True, upload=True,
                      role="structure"),
    "chains": _F("str", "Which chain of it is the target.", default="A", role="chain"),
    "hotspots": _F("str", "Residues on it the binder should touch, with the chain letter.",
                   placeholder="A1156,A1192", role="hotspots", syntax="plain"),
}

_BC2_FIELDS = {
    "project_folder": _F("str", "Where BC2 writes the campaign.", required=True,
                         brief="the design name"),
    "modality": _F("choice", "What is being designed.", default="binder", choices=("binder",)),
    "binder_lengths": _F("range", "Binder length range.", default="60-100",
                         brief="the binder length"),
    "number_of_final_designs": _F("int", "How many accepted designs to stop at.", default=1, min=1,
                                  brief="how many designs"),
    "max_trajectories": _F("int", "Hard cap on trajectories, whatever the acceptance rate.",
                           default=40, min=1),
    "campaign_seed": _F("int", "Random seed for the campaign.", default=11),
    "save_design_frames": _F("bool", "Keep the structure of a rejected trajectory. BC2 ships this "
                             "off, which is why a rejected BC2 trajectory leaves nothing to look "
                             "at while BC1 leaves a PDB per target.", default="true"),
    "forced_targeting": _F("bool", "Hold the binder against the named hotspots.", default="true"),
    "min_iptm_anneal": _F("float", "ipTM floor at the anneal stage.", default=0.3, min=0.0, max=1.0,
                          step=0.05, tier="advanced"),
    "min_iptm_harden": _F("float", "ipTM floor at the harden stage.", default=0.3, min=0.0, max=1.0,
                          step=0.05, tier="advanced"),
    "min_iptm_mutate": _F("float", "ipTM floor at the mutate stage.", default=0.3, min=0.0, max=1.0,
                          step=0.05, tier="advanced"),
    "min_iptm_final": _F("float", "ipTM floor a design must clear to be accepted. BC2's funnel is "
                         "cumulative: a dual-target campaign has to clear every stage on BOTH "
                         "targets.", default=0.5, min=0.0, max=1.0, step=0.05, tier="advanced"),
}

_BC2_ORDER = ("project_folder", "modality", "targets", "binder_lengths",
              "number_of_final_designs", "max_trajectories", "campaign_seed",
              "save_design_frames", "forced_targeting",
              "min_iptm_anneal", "min_iptm_harden", "min_iptm_mutate", "min_iptm_final")


def _bc2_from_brief(v):
    return {"project_folder": "{runs_base}/_bc2_%s" % v["name"],
            "binder_lengths": "%d-%d" % (v["length"][0], v["length"][1]),
            "number_of_final_designs": str(v["n"]),
            "targets.0.name": v["name"],
            "targets.0.target_path": v["target"],
            "targets.0.chains": v["chain"],
            "targets.0.hotspots": ",".join("%s%d" % h for h in v["hotspots"])}


def _bc2_build(values, problems):
    out = {"project_folder": _s(values, "project_folder"),
           "modality": _s(values, "modality", "binder"),
           "targets": [],
           "binder_lengths": _as_pair(_s(values, "binder_lengths", "60-100"), "binder_lengths",
                                      problems, [60, 100]),
           "number_of_final_designs": _as_int(_s(values, "number_of_final_designs", "1"),
                                              "number_of_final_designs", problems, 1),
           "max_trajectories": _as_int(_s(values, "max_trajectories", "40"), "max_trajectories",
                                       problems, 40),
           "campaign_seed": _as_int(_s(values, "campaign_seed", "11"), "campaign_seed", problems, 11),
           "save_design_frames": _as_bool(_s(values, "save_design_frames", "true")),
           "forced_targeting": _as_bool(_s(values, "forced_targeting", "true"))}
    for key in ("min_iptm_anneal", "min_iptm_harden", "min_iptm_mutate", "min_iptm_final"):
        out[key] = _as_float(_s(values, key, str(_BC2_FIELDS[key]["default"])), key, problems,
                             _BC2_FIELDS[key]["default"])
    if not out["project_folder"]:
        problems.append(_problem("project_folder", "missing",
                                 "a BC2 campaign needs a project_folder"))
    for row in rows_in(values, "targets"):
        t = {"name": _s(values, "targets.%d.name" % row),
             "target_path": _s(values, "targets.%d.target_path" % row),
             "chains": _s(values, "targets.%d.chains" % row, "A")}
        if not t["name"] or not t["target_path"]:
            problems.append(_problem("targets.%d.target_path" % row, "missing",
                                     "target %d needs a name and a structure" % (row + 1)))
        hots = _s(values, "targets.%d.hotspots" % row)
        if hots:
            t["hotspots"] = hots
        out["targets"].append(t)
    if not out["targets"]:
        problems.append(_problem("targets.0.target_path", "missing",
                                 "a BC2 campaign needs at least one target"))
    return json.dumps({k: out[k] for k in _BC2_ORDER}, indent=2) + "\n"


def _bc2_parse(text):
    doc = json.loads(text)
    if not isinstance(doc, dict) or set(doc) - set(_BC2_ORDER):
        return None
    ts = doc.get("targets")
    if not isinstance(ts, list) or not ts:
        return None
    vals = {}
    for key in _BC2_ORDER:
        if key == "targets":
            continue
        got = doc.get(key)
        if key in ("binder_lengths",):
            if not (isinstance(got, list) and len(got) == 2):
                return None
            vals[key] = "%s-%s" % (got[0], got[1])
        elif key in _BC2_FIELDS and _BC2_FIELDS[key]["type"] == "bool":
            vals[key] = "true" if got else "false"
        else:
            vals[key] = "" if got is None else str(got)
    for i, t in enumerate(ts):
        if not isinstance(t, dict) or set(t) - set(_BC2_TARGET_FIELDS):
            return None
        for key in _BC2_TARGET_FIELDS:
            vals["targets.%d.%s" % (i, key)] = str(t.get(key) or "")
    return vals


# --------------------------------------------------------------------------- the table

class Spec(object):
    """One config file: how to ask for it, how to write it, how to read it back."""

    def __init__(self, title, fmt, fields, build, parse, from_brief=None, repeats=None, note="",
                 fresh=None):
        self.title = title
        self.fmt = fmt                 # "json" or "jsonl"
        self.fields = fields
        self.build = build
        self.parse = parse
        self.from_brief = from_brief
        self.repeats = repeats or {}   # {"targets": {field: P}}  a list of objects
        self.note = note
        #: Fields whose default is computed when the form opens rather than written down, because
        #: the value has to be different every time. One case: bindcraft's `design_path`.
        self.fresh = fresh or {}


CONFIGS = {
    ("rfd3", "spec"): Spec(
        "RFD3 spec", "json", _RFD3_FIELDS, _rfd3_build, _rfd3_parse, _rfd3_from_brief,
        note="RFD3 is driven by this file and not by parameters, so the contig and the hotspots "
             "live in here. `input` is written as a placeholder and repointed at the uploaded "
             "structure inside the job."),
    ("bindcraft", "settings"): Spec(
        "BindCraft target settings", "json", _BC_FIELDS, _bc_build, _bc_parse, _bc_from_brief,
        fresh={"design_path": lambda values: fresh_design_path(_s(values, "binder_name"))},
        note="BindCraft reads its target from in here, which is why the structure picker and the "
             "accession fetch attach to this field."),
    ("bindcraft2", "config"): Spec(
        "BindCraft 2 campaign", "json", _BC2_FIELDS, _bc2_build, _bc2_parse, _bc2_from_brief,
        repeats={"targets": _BC2_TARGET_FIELDS},
        note="Read off a campaign this lab ran. BC2 takes SEVERAL targets in one campaign; the "
             "job refuses to repoint an uploaded structure when there is more than one, because "
             "one file cannot say which entry it replaces."),
}

#: Config files with no declared format, that get the derived form instead. Their parameter is
#: still a file: load one and every top-level key becomes a field.
DERIVED = (("bindcraft", "advanced"), ("bindcraft", "filters"),
           ("mpnn", "fixed_positions_jsonl"), ("mpnn", "bias_aa_jsonl"),
           ("mpnn", "tied_positions_jsonl"), ("mpnn", "bias_by_res_jsonl"))

#: Which format a derived file is written in. A ProteinMPNN JSONL is one object per line.
DERIVED_FMT = {("mpnn", "fixed_positions_jsonl"): "jsonl",
               ("mpnn", "bias_aa_jsonl"): "jsonl",
               ("mpnn", "tied_positions_jsonl"): "jsonl",
               ("mpnn", "bias_by_res_jsonl"): "jsonl"}

SUFFIX = {"json": ".json", "jsonl": ".jsonl"}

#: What `structure.fetch` is allowed to open when it is loading a config rather than a structure.
#: Passed in by the caller so there is one reader, one size limit and one set of refusals, and so
#: the viewer can never be handed a .json to draw.
LOAD_SUFFIXES = (".json", ".jsonl", ".txt")


def builds(tool, param):
    """Does this file parameter have a form? True for a declared one and for a derived one."""
    return (tool, param) in CONFIGS or (tool, param) in DERIVED


def spec(tool, param):
    return CONFIGS.get((tool, param))


def fmt_of(tool, param):
    s = CONFIGS.get((tool, param))
    return s.fmt if s else DERIVED_FMT.get((tool, param), "json")


def rows_in(values, name):
    """Which rows of a repeated group `values` holds, in order. `targets.0.x` -> row 0."""
    rows = set()
    prefix = name + "."
    for key in values or {}:
        if not key.startswith(prefix):
            continue
        head = key[len(prefix):].split(".", 1)[0]
        if head.isdigit():
            rows.add(int(head))
    return sorted(rows)


def fields(tool, param, values=None):
    """The form for one config file: {name: field}. Repeated groups are flattened by row.

    `values` is only read to decide HOW MANY rows a repeated group has, so a campaign with two
    targets draws two blocks. A declared file with no repeats ignores it entirely.
    """
    s = CONFIGS.get((tool, param))
    if not s:
        return None
    out = {}
    for name, f in s.fields.items():
        out[name] = f
    for group, row_fields in s.repeats.items():
        rows = rows_in(values or {}, group) or [0]
        for i in rows:
            for name, f in row_fields.items():
                out["%s.%d.%s" % (group, i, name)] = f
    return out


def settings_fields(tools):
    """The settings, for the tools in play: every config field that is NOT written by the brief.

    This is the shared section. It is keyed by the field's own name and NOT by the tool, which is
    the whole point: switching generator keeps what was typed. `where` says which files each one
    is written into, so a value that stops applying is visible rather than silently inert.
    """
    out = {}
    for (tool, param), s in sorted(CONFIGS.items()):
        if tools is not None and tool not in tools:
            continue
        for name, f in s.fields.items():
            if f.get("brief"):
                continue
            entry = out.setdefault(name, {"field": f, "where": []})
            entry["where"].append({"tool": tool, "param": param, "title": s.title})
    return out


def catalogue(tools=None):
    """Everything the configuration section needs, as JSON-serialisable data.

    `files` is one entry per config file, keyed `"<tool>.<param>"`, saying whether it has a declared
    form, a derived one, or none and why. `settings` is the SHARED store's fields, which is the part
    that belongs to no tool: it is keyed by the field's own name, so changing the selected tool
    re-points `where` and changes nothing about what was typed.
    """
    files, keys = {}, sorted(set(list(CONFIGS) + list(DERIVED) + list(UNSUPPORTED)))
    for tool, param in keys:
        if tools is not None and tool not in tools:
            continue
        s = CONFIGS.get((tool, param))
        entry = {"tool": tool, "param": param, "fmt": fmt_of(tool, param)}
        if s:
            entry.update(mode="declared", title=s.title, note=s.note,
                         fields=fields(tool, param),
                         repeats=sorted(s.repeats),
                         brief_fields=sorted(n for n, f in s.fields.items() if f.get("brief")))
        elif (tool, param) in DERIVED:
            entry.update(mode="derived", title="%s %s" % (tool, param), fields={}, repeats=[],
                         brief_fields=[],
                         note="No declared format: load the file you have and every setting in it "
                              "becomes a field. Nothing is assumed.")
        else:
            entry.update(mode="none", title="%s %s" % (tool, param), fields={}, repeats=[],
                         brief_fields=[], note=UNSUPPORTED[(tool, param)])
        files["%s.%s" % (tool, param)] = entry
    shared = {}
    for name, entry in settings_fields(tools).items():
        shared[name] = {"field": entry["field"], "where": entry["where"]}
    return {"files": files, "settings": shared}


def from_brief(tool, param, brief):
    """What the brief's facts mean for this file: {field: value}. {} when the brief is unusable."""
    s = CONFIGS.get((tool, param))
    if not s or not s.from_brief:
        return {}
    if [p for p in brief_mod.validate(brief) if p["severity"] == "error"]:
        return {}
    return s.from_brief(brief_mod._values(brief))


def values_from_facts(tool, param, facts, settings=None, values=None):
    """The value dict to build with: the declared defaults, then the shared settings, then the
    brief's facts on top.

    The order IS the rule, and it is the whole reason the two stores can be separate:

      1. the declared default, which is what the tool itself would have done;
      2. the shared settings, keyed by the field's own name, because the person typed them and they
         are not thrown away by changing tool;
      3. the brief's facts, which win because the brief is their single source. A fact is never
         read out of the settings store, so the per-tool spelling cannot be copied raw.

    `values` is anything already filled in for THIS file and wins over all three: an override made
    on the file, deliberately.

    `facts` is the brief already normalised (`brief._values`), or None.
    """
    s = CONFIGS.get((tool, param))
    if not s:
        return dict(values or {})
    out = {}
    for name, f in fields(tool, param, values).items():
        if "default" in f:
            out[name] = str(f["default"])
    for name, make in s.fresh.items():
        out[name] = make(values or {})
    for name, got in (settings or {}).items():
        if name in s.fields and not s.fields[name].get("brief"):
            out[name] = got
    if facts and s.from_brief:
        out.update(s.from_brief(facts))
    out.update({k: v for k, v in (values or {}).items() if v not in (None, "")})
    return out


def values_for(tool, param, brief=None, settings=None, values=None):
    """`values_from_facts`, from a raw brief. An unusable brief contributes no facts at all."""
    facts = None
    if brief and not [p for p in brief_mod.validate(brief) if p["severity"] == "error"]:
        facts = brief_mod._values(brief)
    return values_from_facts(tool, param, facts, settings, values)


# --------------------------------------------------------------------------- derived

def _field_for(value):
    """One top-level key of a loaded file, as a typed field with its current value as the default.

    bool before int on purpose: in Python `isinstance(True, int)` is true, so the other order types
    every flag as a number and the form draws a text box where a checkbox belongs.
    """
    if isinstance(value, bool):
        return P("bool", "From the file you loaded.", default="true" if value else "false")
    if isinstance(value, int):
        return P("int", "From the file you loaded.", default=value)
    if isinstance(value, float):
        return P("float", "From the file you loaded.", default=value)
    if isinstance(value, str):
        return P("str", "From the file you loaded.", default=value)
    # A list, an object, or null. Kept as the JSON it is: nothing is guessed and nothing is lost.
    return P("raw", "From the file you loaded, as JSON because this form cannot type it.",
             default=json.dumps(value))


#: Characters a derived field name may not contain. Every DECLARED field name is written in this
#: repo's own source and is therefore trusted; a DERIVED one is a key out of a file, which may
#: have come from a shared cluster directory nobody here owns. That name becomes an element id and
#: a `for=` in the page, so it is the one route by which file content reaches markup. The page
#: escapes it (a test there pins that), and this refuses it as well, because one guard that can be
#: removed by a well meaning edit is not a guard. Narrow on purpose: a real config key is a
#: setting's name, so this rejects the characters that only matter to HTML and to a shell, and
#: leaves letters, digits, spaces, dots, dashes and underscores alone.
_BAD_IN_KEY = set('<>"\'&`\\')


def _check_key(name):
    """Refuse a derived key that cannot be a form field name, naming it."""
    if not name or len(name) > 128:
        raise ValueError("this file has a key that is empty or longer than 128 characters, "
                         "which is a key no form can label")
    bad = sorted(set(name) & _BAD_IN_KEY) + ([r"a control character"]
                                             if any(ord(c) < 32 for c in name) else [])
    if bad:
        raise ValueError("the key %r contains %s, so this file cannot be shown as a form. "
                         "Nothing is dropped: edit the file, or use it as it is by giving its "
                         "path instead of building it here."
                         % (name, ", ".join(bad)))


def derive(text, fmt="json"):
    """Fields and values inferred from a file. Returns (fields, values).

    JSON: one field per top-level key. JSONL: the same, per line, prefixed `0.`, `1.` and so on,
    because a ProteinMPNN JSONL is one independent object per line.

    A key that cannot be a form field name is REFUSED, not dropped: see `_check_key`. Dropping it
    would lose a setting out of a file this module promises to round trip, and the person would
    get a form that silently describes a different file from the one on disk.
    """
    fields_out, values_out = {}, {}

    def one(prefix, doc):
        if not isinstance(doc, dict):
            raise ValueError("this file's top level is a %s, and a form needs named settings"
                             % type(doc).__name__)
        for key, value in doc.items():
            name = prefix + str(key)
            _check_key(name)
            f = _field_for(value)
            fields_out[name] = f
            values_out[name] = str(f["default"])

    if fmt == "jsonl":
        lines = [ln for ln in (text or "").splitlines() if ln.strip()]
        if not lines:
            raise ValueError("the file is empty")
        for i, line in enumerate(lines):
            one("%d." % i, json.loads(line))
    else:
        one("", json.loads(text))
    return fields_out, values_out


def _value_from(field, text, name, problems):
    t = field.get("type")
    if t == "bool":
        return _as_bool(text)
    if t == "int":
        return _as_int(text, name, problems, field.get("default"))
    if t == "float":
        return _as_float(text, name, problems, field.get("default"))
    if t == "range":
        return _as_pair(text, name, problems)
    if t == "raw":
        return _as_raw(text, name, problems)
    return str(text)


def build_derived(fields_in, values, fmt="json"):
    """Write a derived form back out, in the shape it was read in."""
    problems = []
    if fmt == "jsonl":
        rows = {}
        for name, field in fields_in.items():
            head, _, key = name.partition(".")
            if not head.isdigit() or not key:
                problems.append(_problem(name, "config", "a JSONL field is named <line>.<key>"))
                continue
            rows.setdefault(int(head), {})[key] = _value_from(field, _s(values, name), name, problems)
        text = "".join(json.dumps(rows[i]) + "\n" for i in sorted(rows))
        return text, problems
    doc = {name: _value_from(field, _s(values, name), name, problems)
           for name, field in fields_in.items()}
    return json.dumps(doc, indent=2) + "\n", problems


# --------------------------------------------------------------------------- the two entry points

def build(tool, param, values, fields_in=None):
    """The file's text, and the problems with what it was given. Pure: no clock, no filesystem.

    `fields_in` is the derived form's fields. Without them a declared builder is used, and
    `(tool, param)` with neither is a refusal rather than a guess.
    """
    problems = []
    s = CONFIGS.get((tool, param))
    if s and not fields_in:
        text = s.build(values or {}, problems)
        return text, problems
    if fields_in:
        return build_derived(fields_in, values or {}, fmt_of(tool, param))
    why = UNSUPPORTED.get((tool, param))
    problems.append(_problem(param, "no_builder",
                             why or "%s's %s has no form in this kit" % (tool, param)))
    return "", problems


def text_from_facts(tool, param, facts):
    """The file's text for an already normalised brief. What `brief.apply` calls.

    It raises rather than returning problems, because the brief validates before it gets here and a
    problem at this point is a defect in the translation, not in what the person typed.
    """
    text, problems = build(tool, param, values_from_facts(tool, param, facts))
    if problems:
        raise ValueError("%s's %s could not be built from the brief: %s"
                         % (tool, param, "; ".join(p["message"] for p in problems)))
    return text


def load(tool, param, text):
    """A file you have, as a form. The answer to "carry a file" and "build one" being one screen.

    A declared format is tried first and is only used when it ROUND TRIPS: the file is parsed, built
    again, and the two are compared BY VALUE. A declared form that would lose a key falls through to
    the derived one instead, which is why `parse` is allowed to return None.
    """
    s = CONFIGS.get((tool, param))
    if s:
        try:
            values = s.parse(text)
        except (ValueError, TypeError, KeyError):
            values = None
        if values is not None:
            again, problems = build(tool, param, values)
            if not problems and _same(again, text, s.fmt):
                return {"mode": "declared", "fields": fields(tool, param, values),
                        "values": values, "title": s.title, "note": s.note}
    fmt = fmt_of(tool, param)
    fields_out, values_out = derive(text, fmt)
    return {"mode": "derived", "fields": fields_out, "values": values_out,
            "title": "%s %s" % (tool, param),
            "note": "Built from the file you loaded: every setting in it is a field here. Nothing "
                    "was assumed about the format."}


def _same(a, b, fmt):
    """Equal as DATA, not as text: indentation and key order are not what has to survive."""
    try:
        if fmt == "jsonl":
            la = [json.loads(x) for x in a.splitlines() if x.strip()]
            lb = [json.loads(x) for x in b.splitlines() if x.strip()]
            return la == lb
        return json.loads(a) == json.loads(b)
    except ValueError:
        return False


def write(text, name, dest, fmt="json"):
    """The built file, staged like any picked file, so nothing downstream changes.

    `uploads.save` rather than a plain write: it resolves a name collision by creating the file
    exclusively and counting up, so two builds in the same second cannot have the second overwrite
    a file a plan was already made against.
    """
    base = uploads.safe_name(name or "config", fallback="config")
    if not base.endswith(SUFFIX.get(fmt, ".json")):
        base += SUFFIX.get(fmt, ".json")
    return uploads.save([text.encode("utf-8")], base, dest)


# --------------------------------------------------------------------------- saved configs
# Deliberately NOT called presets: `plain/presets.py` already exists here and means a whole
# pipeline. These are one file, built once and reused: build a bindcraft2 campaign, save it as
# `bulk30`, and the next arm starts from it and changes two numbers.

def saved_dir(base):
    return Path(base) / "configs"


def saved_save(base, name, tool, param, values, fields_in=None):
    """Keep a built config by name, with what built it, so it reopens as a form and not as text."""
    d = saved_dir(base)
    d.mkdir(parents=True, exist_ok=True)
    safe = uploads.safe_name(name, fallback="config")
    if not safe.endswith(".json"):
        safe += ".json"
    doc = {"name": name, "tool": tool, "param": param, "values": values,
           "saved": time.strftime("%Y-%m-%d %H:%M:%S")}
    if fields_in:
        doc["fields"] = fields_in
    (d / safe).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return {"name": safe, "path": str((d / safe).resolve())}


def saved_list(base):
    d = saved_dir(base)
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.glob("*.json")):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        out.append({"name": f.name, "label": doc.get("name") or f.stem,
                    "tool": doc.get("tool"), "param": doc.get("param"),
                    "saved": doc.get("saved")})
    out.sort(key=lambda e: e.get("saved") or "", reverse=True)
    return out


def saved_read(base, name):
    f = saved_dir(base) / uploads.safe_name(name, fallback="config")
    if not f.is_file():
        raise ValueError("no saved config called %r" % name)
    return json.loads(f.read_text(encoding="utf-8"))

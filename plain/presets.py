"""Presets: a named starting point that fills the brief and lays out the chain.

A preset is not a new mechanism. It is a brief (layer B) plus a list of stages (layer C), both of
which the user can still edit afterwards, and a short account of where the numbers came from. The
point is to remove the blank page, not to hide what is being run.

Each preset also carries `missing`: what the pipeline it is named after does that this kit does NOT.
That list is the most useful part of the file. A preset called "pipeline_opt_v2" that quietly skipped
the hotspot check and the ipTM gate would be worse than no preset at all, because the output would
look like opt_v2's output and would not be comparable with it. So the gaps are named, they travel
with the preset into the UI, and a preset whose pipeline cannot be reproduced here at all says so and
refuses to expand (`available=False`) instead of producing something that merely resembles it.

Where the settings come from is recorded per preset in `source`. They were read out of the pipelines'
own stage lists and optimization logs, not from memory.
"""
from .registry import REGISTRY
from . import brief as brief_mod


class Preset(object):
    def __init__(self, name, title, summary, stages=(), brief=None, missing=(), source="",
                 available=True, reason=""):
        self.name, self.title, self.summary = name, title, summary
        self.stages = [dict(s) for s in stages]
        self.brief = dict(brief or {})
        self.missing = list(missing)
        self.source = source
        self.available = available
        self.reason = reason

    def as_dict(self):
        return {"name": self.name, "title": self.title, "summary": self.summary,
                "tools": [s["tool"] for s in self.stages], "brief": dict(self.brief),
                "missing": list(self.missing), "source": self.source,
                "available": self.available, "reason": self.reason,
                "stages": [{"tool": s["tool"], "params": dict(s.get("params") or {}),
                            "note": s.get("note", "")} for s in self.stages]}


PRESETS = [
    Preset(
        name="plain_funnel",
        title="plain funnel (this kit)",
        summary="Generate backbones with RFD3, design sequences with SolubleMPNN, then screen every "
                "sequence with ESMFold2. The cheap screen: no MSA, so it is fast, and what comes out "
                "is a ranked list to take to AF3 in a second run.",
        brief={"num_designs": 24, "binder_len": "60-100"},
        stages=[
            {"tool": "rfd3",
             "params": {"step_scale": "2.0", "gamma_0": "0.4"},
             "note": "Lower step_scale and higher gamma_0 than the RFD3 default, which is what moved "
                     "backbone diversity in opt_v2 (the default 3.0/0.2 was the cause of low "
                     "diversity there, not seed reuse)."},
            {"tool": "mpnn",
             "params": {"num_seqs": "4", "temp": "0.2", "soluble": "true"},
             "note": "Soluble weights, 4 sequences per backbone, and no fixed positions: the "
                     "fixed-position heuristic is what produced 47 to 51 percent alanine in opt_v2."},
            {"tool": "esmfold2",
             "params": {},
             "note": "Single-sequence fold of the complex. The ranking it gives is a screen only: "
                     "cheap predictors disagree with AF3 often enough that nothing should be picked "
                     "on this number alone."},
        ],
        missing=[
            "No filter between stages: every sequence from stage 2 is folded in stage 3. This kit "
            "runs stages, it does not drop designs between them, so ranking and selection happen "
            "afterwards on the metrics table.",
        ],
        source="The funnel in this kit's own CLAUDE.md, run in egfr/: rfd3 -> mpnn -> ESMFold2 screen "
               "-> AF3 on survivors. The rfd3 sampling numbers are the diversity recipe recorded in "
               "pipeline_opt_v2's OPTIMIZATION_LOG.md.",
    ),
    Preset(
        name="opt_v2",
        title="pipeline_opt_v2 style (generation and prediction only)",
        summary="The generation and prediction halves of pipeline_opt_v2: RFD3 backbones, SolubleMPNN "
                "sequences, then AlphaFast, which is the predictor opt_v2 recommends because a cached "
                "target MSA makes it about 2.5 times faster than AF3 on the same inputs.",
        brief={"num_designs": 48, "binder_len": "50-100"},
        stages=[
            {"tool": "rfd3",
             "params": {"step_scale": "2.0", "gamma_0": "0.4"},
             "note": "One of opt_v2's --rfd-subgroup diversity recipes."},
            {"tool": "mpnn",
             "params": {"num_seqs": "8", "temp": "0.2", "soluble": "true"},
             "note": "8 sequences per backbone, as opt_v2 does before its stage 2.6 picks the best one "
                     "per backbone. That pick is not in this kit, so all 8 are folded."},
            {"tool": "alphafast",
             "params": {},
             "note": "Worth it only with the target MSA already in the cache; without one this is not "
                     "faster than AF3."},
        ],
        missing=[
            "No hotspot check after generation, so a backbone that binds somewhere else is still "
            "carried forward. opt_v2 drops those before sequence design.",
            "No stage 2.6: opt_v2 folds the single best sequence per backbone, this folds all of them.",
            "No ipTM/pLDDT gate, and no ipSAE, pDockQ or Ramachandran filter. Nothing is rejected "
            "here; the metrics table is produced and the selection is yours.",
            "No stage 4.7 monomer consistency check (ESMFold2 of the binder alone, RMSD against the "
            "complex), which is what catches a binder that only folds while the target holds it.",
            "No PLM_Sol scoring and no sequence clustering before prediction.",
        ],
        source="pipeline_opt_v2's stage list and its OPTIMIZATION_LOG.md: the --fixed-mode none "
               "finding, the RFD3 diversity recipes, and the AlphaFast recommendation.",
    ),
    Preset(
        name="bdark",
        title="pipeline_bdark style (dual target)",
        summary="One binder that engages two independent targets through the same face, ranked by its "
                "weaker side.",
        available=False,
        reason="This kit is single target, and the gap is in the method, not in the plumbing. bdark's "
               "binders come out of BindCraft's dual-target driver, which optimises one sequence by "
               "backpropagating through both AF2 multimers at once with an adaptive weakest-link "
               "weight. Generating against one target and then folding the result against a second "
               "one is a different method, and it would produce worse binders while wearing this "
               "preset's name, so it is not offered.",
        missing=[
            "The dual-target driver (bindcraft_dual.py) is not in this kit; the wired `bindcraft` is "
            "the single-target CLI.",
            "The adaptive per-target weight, softmax(loss_i / T), which makes the optimisation chase "
            "whichever target is currently worse.",
            "The AND-gate: a combine step that ranks by min(ipTM_primary, ipTM_secondary) and counts "
            "only a design that passes on both sides.",
            "A second target anywhere in the brief. Adding one means a second predictor stage per "
            "design and a combine step, which is real work rather than a preset.",
        ],
        source="pipeline_bdark's stage list (0, 2.6, 3, 4, 4.5, 4.6, 4.6b, 5) and its dual driver on "
               "the cluster. Recorded here so the gap is visible now rather than discovered later.",
    ),
]

BY_NAME = {p.name: p for p in PRESETS}


def catalogue():
    return [p.as_dict() for p in PRESETS]


def get(name):
    return BY_NAME.get(name)


def expand(name, values, staging=None):
    """Turn a preset plus the user's brief into stages ready for `chain.plan_chain`.

    Returns {"ok", "stages", "notes", "problems", "preset"}. Only the first stage is filled from the
    brief: it is the one that reads the target. Every later stage gets its parameters from the preset
    and its input from the chain wiring, which is the whole reason the brief does not have to know
    anything about them.
    """
    p = get(name)
    if not p:
        return {"ok": False, "stages": [], "notes": [], "problems": [
            {"param": "preset", "code": "unknown_preset", "severity": "error",
             "message": "%r is not a preset in this kit" % (name,)}]}
    if not p.available:
        return {"ok": False, "stages": [], "notes": [], "preset": p.as_dict(), "problems": [
            {"param": "preset", "code": "preset_unavailable", "severity": "error",
             "message": "%s cannot be run from this kit. %s" % (p.title, p.reason)}]}

    merged = dict(p.brief)
    merged.update({k: v for k, v in (values or {}).items() if v not in (None, "")})
    first = p.stages[0]["tool"]
    params, notes, problems = brief_mod.apply(merged, first, staging=staging)
    if problems:
        return {"ok": False, "stages": [], "notes": list(notes), "problems": list(problems),
                "preset": p.as_dict()}

    stages, out_notes = [], []
    problems = list(problems)
    for i, s in enumerate(p.stages):
        tool = s["tool"]
        if tool not in REGISTRY:
            problems.append({"param": "tool", "stage": i, "code": "unknown_tool", "severity": "error",
                             "message": "preset %s names %r, which is not a tool here" % (p.name, tool)})
            continue
        # The preset's own sampling settings go in first, then what the brief derived, so a value the
        # user typed always wins over a value the preset merely suggested.
        sp = {k: v for k, v in (s.get("params") or {}).items()
              if k in (REGISTRY[tool].get("params") or {})}
        if i == 0:
            sp.update(params)
        stages.append({"tool": tool, "params": sp, "after": None if i == 0 else i - 1})
        if s.get("note"):
            out_notes.append({"stage": i, "tool": tool, "message": s["note"]})
    return {"ok": not problems, "stages": stages, "notes": list(notes) + out_notes,
            "problems": problems, "preset": p.as_dict()}


def dropped_params(name):
    """Preset parameters that no longer exist in the registry, so a stale preset is visible.

    Worth keeping even though `expand` already filters them out: a renamed adapter parameter would
    otherwise make a preset silently stop setting something it was written to set, and the test below
    is what catches that.
    """
    p = get(name)
    out = []
    for s in (p.stages if p else []):
        known = REGISTRY.get(s["tool"], {}).get("params") or {}
        for k in (s.get("params") or {}):
            if k not in known:
                out.append((s["tool"], k))
    return out

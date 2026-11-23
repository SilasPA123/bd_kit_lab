"""A pipeline: the three steps every funnel in this lab has, plus the filters between them.

Why this module exists, and why `plain/chain.py` was not enough. A chain is a list of tools with the
plumbing between them worked out. That is the mechanism, and it is the wrong thing to hand somebody
who is designing a binder, for two reasons this kit learned the hard way:

- a chain has no notion of WHAT a stage is for, so "swap RFdiffusion3 for RFD4" looked like
  "delete three stages and build another chain", when it is one choice inside one step;
- a chain had nowhere to put a filter, so every preset ended up admitting "no filter between
  stages: every sequence from stage 2 is folded in stage 3". That is not a funnel. A funnel is
  exactly the filters: generation is cheap, prediction is not, and what makes the shape worth the
  name is what gets dropped in between.

So a pipeline here is a list of STEPS, each with a ROLE:

    backbone    something that makes backbones (rfd1, rfd3, rfd4, bindcraft, ...)
    sequence    something that writes sequences for them (ProteinMPNN)
    structure   something that folds those sequences against the target (AF3, AlphaFast, ESMFold2)
    filter      something that drops designs and says why (plain/registry.py category "filter")

The three fundamental roles are the ones in `registry.ROLES`; `filter` is not one of them, because a
filter is not a step of the method, it is a decision about the step before it. A pipeline may hold
any number of them, in any legal position, which is what makes "screen with ESMFold2, gate, then
AF3 on the survivors" expressible as a pipeline rather than as two runs and a spreadsheet.

What is legal is NOT a rule in this file. It is `chain.LINKS`: a filter may sit between A and B
exactly when there is a link from A to it and from it to B. A position that is not offered has a
reason in `chain.WHY_NOT`, and the UI shows it, because "not offered" and "offered and quietly does
nothing" are very different things to the person using it.

Everything here is a pure function of the steps the caller holds. There is no pipeline object on the
server and nothing is remembered between calls: the editor owns the list, every answer is recomputed
from it, and a plan still describes exactly one script per stage. Stdlib only.
"""
from . import brief as brief_mod
from . import chain
from .registry import MULTI_INPUT, REGISTRY, ROLES, by_role, filters

#: What each role is for, in the words the editor shows above its row.
ROLE_TITLES = {
    "backbone": ("Backbone generation",
                 "Something that produces binder backbones against the target. The brief is "
                 "translated into whichever one you pick, in that tool's own spelling."),
    "sequence": ("Sequence design",
                 "Sequences for those backbones. SolubleMPNN with no fixed positions is what fixed "
                 "the 47 to 51 percent alanine in pipeline_opt_v2."),
    "structure": ("Structure validation",
                  "Fold each sequence against the target and score the complex. Two of these with a "
                  "filter in between is the cheap-screen-then-AF3 funnel."),
}

#: Brief fields that flow into a step's parameters, per tool, and under which parameter name.
#:
#: Declarative and per tool on purpose, the same reason `plain/brief.py` is: the hotspot residues
#: are `A384,A408` for the backbone filter and `[A384,A408]` for rfd1, and a filter stage given the
#: bracketed form would reject every design for a typo. Nothing is inferred from a pattern.
BRIEF_TO_PARAM = {
    "filter_backbones": {"hotspots": "hotspots", "target_chain": "target_chain",
                         "target_range": "target_span"},
}

#: Why a particular one of those was written, where the generic sentence would be too vague to act
#: on. Keyed (tool, param). The notes are read by the person doing the final check, so a value whose
#: purpose is not obvious from its name needs its own line.
BRIEF_WHY = {
    ("filter_backbones", "target_span"):
        "the filter measures on the GENERATOR'S output, and a generator does not have to hand the "
        "target back with the numbering it was given: rfd3 and rfd4 renumber it from 1, rfd1 keeps "
        "it (all three checked on real output). The span is what maps A522 onto whichever residue "
        "that is here, by position, checked against the chain's own length, so a generator that "
        "kept its numbering is left alone. Without it a perfectly good backbone is dropped for a "
        "numbering mismatch.",
}

#: Why an AND-gate refuses a mixed pair. One sentence, in three places (here, `chain.normalise`
#: and `combine_targets.py` itself), so the refusal reads the same wherever you meet it.
MIXED_WHY = ("min() across DIFFERENT predictors measures the predictor and not the weaker target: this kit's ESMFold2 writes a complex ipTM of 0.20 to 0.47 where AF3 writes 0.7 to 0.9 for the same complex, so the weakest side would be the ESMFold2 one every time and the other target would stop being measured at all. Fold every target with the same predictor.")

#: A step's one-line description, built from its own parameters. This is what the flowchart node and
#: the final check both read, so there is one account of what a step does, not two.
_DESCRIBE = {
    "filter_backbones": lambda p: (
        ("hotspot contact: %s of %s within %s A"
         % (p.get("min_hotspots", 1), p.get("hotspots") or "none given", p.get("cutoff", 6.0)))
        + (", numbered as in %s" % p["target_span"] if p.get("target_span") else "")
        + (", keep %s closest" % p.get("max_keep")
           if str(p.get("max_keep", "0")) not in ("0", "") else "")),
    "filter_seqs": lambda p: ", ".join(
        [("best %s per backbone" % p.get("best_per_backbone", 1))
         if str(p.get("best_per_backbone", 1)) not in ("0", "") else "all designs kept"]
        + (["at most %s%% %s" % (p.get("max_aa_pct", 40), p.get("aa", "A"))]
           if str(p.get("max_aa_pct", 40)) not in ("0", "0.0", "") else [])
        + (["overall cap %s" % p.get("max_total")]
           if str(p.get("max_total", "0")) not in ("0", "") else [])),
    "filter_structures": lambda p: ", ".join(
        ["%s >= %s" % (k, p.get(v)) for k, v in (("ipTM", "min_iptm"), ("pLDDT", "min_plddt"),
                                                 ("pTM", "min_ptm"), ("rank", "min_ranking"))
         if str(p.get(v, "0")) not in ("0", "0.0", "")]
        + (["top %s by %s" % (p.get("top_n"), p.get("rank_by", "iptm"))]
           if str(p.get("top_n", "0")) not in ("0", "") else [])
        + (["no clashes"] if str(p.get("no_clash", "")).lower() == "true" else [])) or "report only",
    "combine_targets": lambda p: ("AND-gate on %s, weakest side >= %s"
                                  % (p.get("metric", "iptm"), p.get("min_weakest", 0))
                                  if str(p.get("min_weakest", "0")) not in ("0", "0.0", "")
                                  else "AND-gate on %s, ranking only" % p.get("metric", "iptm")),
    "mpnn": lambda p: ", ".join(
        ["%s sequences per backbone" % p.get("num_seqs", 8), "T=%s" % p.get("temp", 0.2)]
        + (["soluble weights"] if str(p.get("soluble", "")).lower() == "true" else [])),
    "rfd1": lambda p: "%s backbones, contigs %s" % (p.get("num_designs", 10),
                                                    p.get("contigs") or "not set yet"),
    "rfd3": lambda p: ", ".join(["%s batches" % p.get("n_batches", 1)]
                                + (["step_scale %s" % p.get("step_scale")] if p.get("step_scale") else [])
                                + (["gamma_0 %s" % p.get("gamma_0")] if p.get("gamma_0") else [])),
    "rfd4": lambda p: ", ".join([p.get("mode", "generate")]
                                + (["%s replicates" % p.get("num_replicates")]
                                   if p.get("num_replicates") else [])
                                + (["hotspots %s" % p.get("hotspots")] if p.get("hotspots") else [])),
    "af3": lambda p: _pred(p, "jackhmmer MSA"),
    "alphafast": lambda p: _pred(p, "MMseqs2 MSA"),
    "esmfold2": lambda p: ", ".join(
        ["single sequence, no MSA", "designed chain %s" % p.get("designed_chains", "A")]
        + _second_target(p)),
}


def _pred(p, msa):
    """One line for a predictor: how many samples, where its MSA comes from, which target."""
    bits = ["%s samples per seed" % p.get("num_samples", 5)]
    bits.append("MSA already in the JSON" if str(p.get("no_msa", "")).lower() == "true" else msa)
    return ", ".join(bits + _second_target(p))


def _second_target(p):
    """The dual-target case, spelled out, because a silent one is the failure it exists to prevent."""
    if not p.get("target_pdb"):
        return []
    return ["against %s chain %s" % (str(p["target_pdb"]).rsplit("/", 1)[-1],
                                     p.get("target_chain", "A"))]


def role_of(tool):
    """The role a tool fills. A filter is a filter; everything else follows its registry category."""
    cat = REGISTRY.get(tool, {}).get("category")
    if cat == "filter":
        return "filter"
    return cat if cat in ROLES else (cat or "other")


def describe(tool, params):
    fn = _DESCRIBE.get(tool)
    if not fn:
        return ""
    try:
        return fn(dict(params or {}))
    except (KeyError, TypeError, ValueError):
        # Narrow on purpose, and tested: the first version of this caught everything, and a
        # `p["key"]` where a `p.get("key", default)` belonged showed up as a step with a blank
        # description instead of as a failure. `tests/unit/test_pipeline.py` calls every entry here
        # with no parameters at all, which is what that bug looked like.
        return ""


def catalogue(health=None):
    """Everything the editor needs to offer a choice: the roles, their tools, and the filters.

    `health` is passed through so a tool that this account cannot run is shown as unavailable in the
    place where it would be picked, rather than after a plan fails.
    """
    tools = (health or {}).get("tools", {}) if health else {}

    def entry(name):
        r = REGISTRY.get(name, {})
        return {"name": name, "summary": r.get("summary", ""),
                "status": (tools.get(name) or {}).get("status", "unchecked"),
                "gpu": bool(r.get("gpu", True)), "role": role_of(name),
                "describes": name in _DESCRIBE}

    # `brief_to_param` is BRIEF_TO_PARAM as data, because a form needs it to know that a step's
    # parameter is the brief's answer rather than a question of its own. There are two ways a value
    # gets there and only one of them leaves a note: `build` notes what IT filled, while a preset
    # has already been expanded through `build` before the editor sees it, so by then the parameter
    # is non-empty and nothing is noted. Both have to look the same on screen or the same question
    # is asked twice, in two spellings (`target_range` in the brief, `target_span` on the gate).
    out = {"roles": [], "filters": [entry(f) for f in filters()],
           "multi_input": list(MULTI_INPUT), "brief_fields": sorted(brief_mod.FIELDS),
           "brief_to_param": {t: dict(m) for t, m in BRIEF_TO_PARAM.items()}}
    for role in ROLES:
        title, why = ROLE_TITLES.get(role, (role, ""))
        names = by_role(role)
        out["roles"].append({"role": role, "title": title, "why": why,
                             "tools": [entry(n) for n in names],
                             "brief_driven": [n for n in names if n in brief_mod.TOOLS]})
    return out


def _parents_for(steps, i):
    """The stages a step reads, as indices, with the defaults the editor relies on.

    Three cases, and only the first is a guess: a normal step follows the one before it, which is
    what makes a linear pipeline need no wiring at all. An AND-gate defaults to EVERY structure step
    before it, because that is what a dual-target run is and anything else would be an arbitrary
    pick between two targets. A root step reads nothing.
    """
    st = steps[i]
    if st.get("root"):
        return []
    if st.get("after") is not None:
        a = st["after"]
        return [int(x) for x in a] if isinstance(a, (list, tuple)) else [int(a)]
    if st.get("tool") in MULTI_INPUT:
        return [j for j in range(i) if role_of(steps[j].get("tool")) == "structure"]
    return [i - 1] if i else []


def normalise(steps):
    """Fill in each step's role, parents and label; report what cannot be wired.

    Returns (steps, problems). Problems are returned rather than raised so the editor can show all
    of them at once, and every one of them names the step number the person is looking at.
    """
    out, problems = [], []
    steps = [dict(s) for s in (steps or [])]
    for i, st in enumerate(steps):
        s = dict(st)
        s["index"] = i
        s["params"] = dict(s.get("params") or {})
        tool = s.get("tool")
        s["role"] = role_of(tool)
        if tool not in REGISTRY:
            problems.append({"param": "tool", "stage": i, "code": "unknown_tool", "severity": "error",
                             "message": "step %d: %r is not a tool in this kit" % (i + 1, tool)})
            out.append(s)
            continue
        if not REGISTRY[tool].get("wired"):
            problems.append({"param": "tool", "stage": i, "code": "unwired", "severity": "error",
                             "message": "step %d: %s is in the catalogue but has no adapter here"
                                        % (i + 1, tool)})
        parents = _parents_for(steps, i)
        s["after"] = (parents if tool in MULTI_INPUT else (parents[0] if parents else None))
        if not parents and i > 0 and not s.get("root"):
            problems.append({"param": "after", "stage": i, "code": "orphan", "severity": "error",
                             "message": "step %d (%s) has nothing to read: give it a step to follow, "
                                        "or mark it as reading a directory that already exists"
                                        % (i + 1, tool)})
        for a in parents:
            if not (0 <= a < i):
                problems.append({"param": "after", "stage": i, "code": "bad_after", "severity": "error",
                                 "message": "step %d can only read a step before it" % (i + 1)})
                continue
            prev = steps[a].get("tool")
            if not chain.link_for(prev, tool):
                problems.append({"param": "tool", "stage": i, "code": "no_link", "severity": "error",
                                 "message": "step %d: %s cannot take over from %s. %s"
                                            % (i + 1, tool, prev, chain.why_not(prev, tool))})
        if tool in MULTI_INPUT and len(set(parents)) < 2:
            problems.append({"param": "after", "stage": i, "code": "needs_parents", "severity": "error",
                             "message": "step %d (%s) compares a design across targets, so it needs "
                                        "at least two structure steps before it. With one there is "
                                        "nothing to compare and the ranking is the one you already "
                                        "have." % (i + 1, tool)})
        out.append(s)
    if not out:
        problems.append({"param": "tool", "stage": 0, "code": "empty", "severity": "error",
                         "message": "a pipeline needs at least one step"})
    return out, problems


def insertable(steps, pos):
    """Tools that could be inserted at `pos`, with the ones that cannot and why.

    Legality comes from `chain.LINKS` and nothing else: the candidate has to be able to read the
    step before the gap and to hand over to the step after it. That is why this is computed rather
    than listed: adding one link in chain.py makes a new position legal everywhere at once.
    """
    steps = [dict(s) for s in (steps or [])]
    before = steps[pos - 1].get("tool") if 0 < pos <= len(steps) else None
    after = steps[pos].get("tool") if 0 <= pos < len(steps) else None
    # For an AND-gate, what counts is not how many predictions happened but how many were made
    # with the SAME predictor, since that is the only comparison its min() can mean.
    _preds = [x.get("tool") for x in steps[:pos] if role_of(x.get("tool")) == "structure"]
    targets = max([_preds.count(t) for t in set(_preds)] or [0])
    _mixed = len(set(_preds)) > 1 and targets < 2
    ok, no = [], []
    for name in filters() + [t for r in ROLES for t in by_role(r)]:
        reasons = []
        if before is not None and not chain.link_for(before, name):
            reasons.append(chain.why_not(before, name))
        if after is not None and not chain.link_for(name, after):
            reasons.append(chain.why_not(name, after))
        if before is None and after is not None and not chain.link_for(name, after):
            reasons.append(chain.why_not(name, after))
        if name in MULTI_INPUT and targets < 2:
            # An AND-gate reads one predictor stage per target, so offering it where only one (or
            # no) prediction has happened would put a step on the canvas that cannot be wired. The
            # link check above cannot see this: it asks about the pair, and this is about the graph.
            if _mixed:
                reasons.append("%s ranks a design by its weakest target, and the %d structure "
                               "steps before it use different predictors. %s"
                               % (name, len(_preds), MIXED_WHY))
            else:
                reasons.append("%s compares the same design across targets, so it needs at least "
                               "two structure steps before it with the SAME predictor, one per "
                               "target. There %s %d here."
                               % (name, "is" if targets == 1 else "are", targets))
        if reasons:
            no.append({"tool": name, "why": " ".join(dict.fromkeys(reasons))})
        else:
            ok.append(name)
    return {"pos": pos, "before": before, "after": after, "can": ok, "cannot": no}


def alternatives(steps, index):
    """Other tools that could fill the same step, keeping both of its joins intact.

    This is what makes a step a step rather than a line in a list: the question "what else could do
    this job here" has an answer that depends on its neighbours, not on the tool's category alone.
    """
    steps = [dict(s) for s in (steps or [])]
    if not (0 <= index < len(steps)):
        return {"can": [], "cannot": []}
    cur = steps[index].get("tool")
    role = role_of(cur)
    pool = filters() if role == "filter" else by_role(role)
    before = steps[index - 1].get("tool") if index > 0 and not steps[index].get("root") else None
    after = steps[index + 1].get("tool") if index + 1 < len(steps) else None
    ok, no = [], []
    for name in pool:
        reasons = []
        if before is not None and not chain.link_for(before, name):
            reasons.append(chain.why_not(before, name))
        if after is not None and not chain.link_for(name, after):
            reasons.append(chain.why_not(name, after))
        (ok if not reasons else no).append(
            name if not reasons else {"tool": name, "why": " ".join(dict.fromkeys(reasons))})
    return {"current": cur, "role": role, "can": ok, "cannot": no}


def build(pipeline, staging=None):
    """Turn {brief, steps} into stages ready for `chain.plan_chain`.

    The brief fills the FIRST step, because that is the one that reads the target, and then the
    values it derived travel to the steps that need them by the table at the top of this file. Every
    one of them is a `setdefault`: a value the person typed into a step always wins over a value the
    brief merely implied, which is the same rule `plain/brief.py` follows for the generator itself.

    Returns {ok, stages, notes, problems, steps}. `notes` says, per step, what was written and why,
    and that list is the honest part: it is how you see that the backbone filter is gating on the
    same residues the generator was told to aim at.
    """
    steps, problems = normalise((pipeline or {}).get("steps"))
    values = dict((pipeline or {}).get("brief") or {})
    notes = []
    if any(p["severity"] == "error" for p in problems):
        return {"ok": False, "stages": [], "notes": notes, "problems": problems, "steps": steps}

    first = steps[0]
    if first.get("role") == "backbone" and not first.get("root"):
        params, bnotes, bprobs = brief_mod.apply(values, first["tool"], staging=staging)
        if bprobs:
            return {"ok": False, "stages": [], "notes": list(bnotes), "problems": list(bprobs),
                    "steps": steps}
        notes += list(bnotes)
        for k, v in params.items():
            first["params"].setdefault(k, v)
    elif values.get("target") and first.get("role") != "backbone":
        notes.append({"stage": 0, "tool": first.get("tool"),
                      "message": "this pipeline does not start from a generator, so the brief's "
                                 "target is not written anywhere. The first step reads what its own "
                                 "parameters point at."})

    for s in steps:
        for field, param in BRIEF_TO_PARAM.get(s["tool"], {}).items():
            val = values.get(field)
            if val in (None, "") or param not in (REGISTRY[s["tool"]].get("params") or {}):
                continue
            if s["params"].get(param) in (None, ""):
                s["params"][param] = str(val)
                why = BRIEF_WHY.get((s["tool"], param)) or (
                    "so this gate is about the same residues the generator was aimed at")
                # `field` and `value` are here so a form can show the param as ANSWERED instead of
                # drawing an empty box beside a brief that already holds the answer. Without them
                # the only machine-readable part of this note was the parameter's name, and an
                # editor was left parsing the sentence to find out which brief field to point at.
                notes.append({"stage": s["index"], "tool": s["tool"], "param": param,
                              "field": field, "value": str(val),
                              "message": "taken from the brief's %s: %s" % (field, why)})

    stages = [{"tool": s["tool"], "params": dict(s["params"]), "after": s.get("after"),
               "root": bool(s.get("root")), "label": s.get("label", ""),
               "overrides": dict(s.get("overrides") or {})} for s in steps]
    return {"ok": True, "stages": stages, "notes": notes, "problems": problems, "steps": steps}


def flow(pipeline, staging=None):
    """The pipeline as a graph the editor can draw and argue with.

    Nodes carry their role, what the step does in one line, and whether this account can run the
    tool. Edges carry the LINK's own sentence and the parameter it fills, which is the part worth
    seeing: an arrow in a diagram is a claim that two stages fit together, and here that claim is
    the same object the submitted script is built from.
    """
    built = build(pipeline, staging=staging)
    steps = built["steps"]
    nodes, edges = [], []
    run_dirs = ["<step %d>" % (i + 1) for i in range(len(steps))]
    info = []
    if built["ok"] and steps:
        try:
            _st, info = chain.wire(built["stages"], run_dirs, _FAKE_PROF)
        except Exception:
            info = []
    for i, s in enumerate(steps):
        r = REGISTRY.get(s["tool"], {})
        nodes.append({"index": i, "tool": s["tool"], "role": s.get("role"),
                      "label": s.get("label", ""), "root": bool(s.get("root")),
                      "gpu": bool(r.get("gpu", True)),
                      "does": describe(s["tool"], s["params"]),
                      "summary": r.get("summary", ""),
                      "drops": s.get("role") == "filter"})
        parents = _parents_for(steps, i)
        for a in parents:
            link = chain.link_for(steps[a].get("tool"), s["tool"])
            filled = (info[i].get("filled") if i < len(info) else None) or {}
            edges.append({"from": a, "to": i, "note": link.note if link else "",
                          "param": filled.get("param", link.param if link else ""),
                          "needs_push": bool(link.needs_push) if link else False})
    return {"nodes": nodes, "edges": edges, "problems": built["problems"],
            "notes": built["notes"], "ok": built["ok"]}


#: `flow` renders the wiring without a cluster, so it needs the few profile values `chain.wire`
#: reads. It is never used to submit anything: `plan` and `submit` take the real profile.
_FAKE_PROF = {"runtime": {"main_venv": "<venv>"}, "runs": {"base_dir": "<runs>"},
              "ssh": {"remote_repo_dir": "<repo>"}}

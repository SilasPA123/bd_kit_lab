"""Presets: one of the lab's real pipelines, as a pipeline you can still edit.

A preset is not a new mechanism. It is a brief (`plain/brief.py`) plus a list of STEPS
(`plain/pipeline.py`), both of which stay editable afterwards, and an account of where the numbers
came from. The point is to remove the blank page, not to hide what is being run.

Why these read differently than they used to. Before filters existed, this kit could only run tools
one after another, so every preset carried a line admitting "no filter between stages: every
sequence from stage 2 is folded in stage 3", and the one named after pipeline_opt_v2 skipped the
hotspot check and the ipTM gate, which are most of what opt_v2 IS. A pipeline without its filters is
not a cheaper version of that pipeline, it is a different experiment wearing its name: the output
would look comparable and would not be. The filters are here now, so the presets carry them, with
the thresholds the pipelines themselves use.

Each preset still carries `missing`: what the pipeline it is named after does that this kit does
NOT. That list is the most useful part of the file, and it is shorter than it was.

`needs` is the other half of being honest: a step parameter that only the person can supply, such as
a directory of sequences that already exists on the cluster, or a second target. The editor marks
those fields instead of letting a plan fail on them later.

Where the settings come from is recorded per preset in `source`. They were read out of the
pipelines' own stage lists and scripts, not from memory.
"""
from . import pipeline as pipeline_mod
from .registry import REGISTRY


class Preset(object):
    def __init__(self, name, title, summary, steps=(), brief=None, missing=(), source="",
                 available=True, reason="", needs=()):
        self.name, self.title, self.summary = name, title, summary
        self.steps = [dict(s) for s in steps]
        self.brief = dict(brief or {})
        self.missing = list(missing)
        self.source = source
        self.available = available
        self.reason = reason
        self.needs = [dict(n) for n in needs]

    def as_dict(self):
        steps = []
        for i, s in enumerate(self.steps):
            steps.append({"index": i, "tool": s["tool"], "params": dict(s.get("params") or {}),
                          "note": s.get("note", ""), "role": pipeline_mod.role_of(s["tool"]),
                          "root": bool(s.get("root")), "label": s.get("label", ""),
                          "after": s.get("after"),
                          "does": pipeline_mod.describe(s["tool"], s.get("params") or {})})
        return {"name": self.name, "title": self.title, "summary": self.summary,
                "tools": [s["tool"] for s in self.steps], "brief": dict(self.brief),
                "missing": list(self.missing), "source": self.source,
                "available": self.available, "reason": self.reason,
                "needs": [dict(n) for n in self.needs], "steps": steps,
                # Kept under the old key as well: the GUI and `launch.py presets` both read
                # `stages`, and a preset is the one object in this kit that outside code names.
                "stages": steps}


PRESETS = [
    Preset(
        name="plain_funnel",
        title="plain funnel (this kit)",
        summary="The whole shape in one run: RFD3 backbones, a hotspot check, SolubleMPNN sequences, "
                "the best one per backbone, a cheap ESMFold2 fold of every survivor, a confidence "
                "gate, and AF3 only on what is left. The screen is cheap because it needs no MSA; "
                "the gate after it is what makes running two predictors worth anything.",
        brief={"num_designs": 24, "binder_len": "60-100"},
        steps=[
            {"tool": "rfd3",
             "params": {"step_scale": "2.0", "gamma_0": "0.4"},
             "note": "Lower step_scale and higher gamma_0 than the RFD3 default, which is what moved "
                     "backbone diversity in opt_v2 (the default 3.0/0.2 was the cause of low "
                     "diversity there, not seed reuse)."},
            {"tool": "filter_backbones",
             "params": {"cutoff": "6.0", "min_hotspots": "1"},
             "note": "The hotspots come from the brief, so this gate asks about the same residues "
                     "the generator was aimed at. CA to CA at 6 A, any one of them a pass. It runs "
                     "before sequence design because a backbone that binds elsewhere otherwise "
                     "costs a sequence design and a prediction per sequence before anything notices."},
            {"tool": "mpnn",
             "params": {"num_seqs": "8", "temp": "0.2", "soluble": "true"},
             "note": "Soluble weights, 8 sequences per backbone, and no fixed positions: the "
                     "fixed-position heuristic is what produced 47 to 51 percent alanine in opt_v2, "
                     "and bias_aa against alanine moved it by under one point."},
            {"tool": "filter_seqs",
             "params": {"best_per_backbone": "1", "max_aa_pct": "40", "aa": "A"},
             "note": "One sequence per backbone, so the prediction budget is spent on backbones "
                     "rather than on whichever one happened to be sampled most, plus the "
                     "composition limit."},
            {"tool": "esmfold2",
             "params": {"designed_chains": "B"},
             "note": "Single-sequence fold of the complex: no MSA, so it is fast. A screen only. It "
                     "writes pLDDT on the 0 to 1 scale where AF3 writes 0 to 100, both tagged the "
                     "same way in the CIF, so `scripts/_metrics.py` converts the fractional form "
                     "and says so. Without that the `min_plddt 70` below rejected every design and "
                     "reported nothing wrong."},
            {"tool": "filter_structures",
             "params": {"min_plddt": "70", "top_n": "25", "rank_by": "plddt",
                        "designed_chains": "B"},
             "note": "Gates on binder pLDDT and NOT on ipTM, on purpose, and the reason is now "
                     "measured rather than assumed. ESMFold2 does write a complex ipTM (it was an "
                     "open question here until a live chain on 2026-11-20 showed 0.20, 0.28, 0.29 "
                     "and 0.47 for four backbones that had all passed the hotspot gate). Single "
                     "sequence and no MSA makes it pessimistic about a de novo interface, so a 0.7 "
                     "floor here is a sieve with no holes. Binder pLDDT on the same four was 57.9 "
                     "to 71.8, which separates them. top_n is what caps the AF3 bill. The proof "
                     "arrived on 2026-11-22: the one survivor of this gate, RFD_4_seq1, had "
                     "ESMFold2 ipTM 0.28 and AF3 ipTM 0.87 on a byte-identical complex, and the "
                     "two models contact the same patch of the target (22 of 25 residues within "
                     "5 A, jaccard 0.65). ESMFold2 found the pose and doubted it. An ipTM floor "
                     "here would have thrown away the best design in the batch."},
            {"tool": "af3",
             "params": {"num_samples": "5"},
             "note": "The confirmation, on the survivors only, which is the whole point of the two "
                     "steps above. Its ipTM is the number worth gating on, in a second pass."},
        ],
        missing=[
            "ipSAE, pDockQ and the Ramachandran outlier fraction are not computed in this kit, so "
            "no gate offers them. Each filter's report.tsv names what it did and did not measure.",
            "No monomer consistency check (ESMFold2 of the binder alone, RMSD against the complex), "
            "which is what catches a binder that only folds while the target holds it.",
            "No gate after the AF3 step: it is the last one, so its metrics table is the output. Add "
            "a second confidence filter after it if you want the shortlist decided inside the run.",
            "Nothing is ranked across runs. Each filter's report covers its own run only.",
        ],
        source="This kit's own funnel as run in egfr/: rfd3 -> mpnn -> ESMFold2 screen -> AF3 on the "
               "survivors. The rfd3 sampling numbers are the diversity recipe in pipeline_opt_v2's "
               "OPTIMIZATION_LOG.md; the three filters are its ported stages.",
    ),
    Preset(
        name="opt_v2",
        title="pipeline_opt_v2 style (GEF binders)",
        summary="opt_v2's own shape with its own thresholds: RFD3 on a diversity recipe, the hotspot "
                "contact check, SolubleMPNN, the stage 2.6 pick of the best sequence per backbone, "
                "then AlphaFast and the ipTM 0.70 / pLDDT 70 gate of stage 4.6.",
        brief={"num_designs": 48, "binder_len": "50-100"},
        steps=[
            {"tool": "rfd3",
             "params": {"step_scale": "2.0", "gamma_0": "0.4"},
             "note": "One of opt_v2's --rfd-subgroup diversity recipes."},
            {"tool": "filter_backbones",
             "params": {"cutoff": "6.0", "min_hotspots": "1"},
             "note": "opt_v2's hotspot check, in the position opt_v2 runs it: after generation and "
                     "before sequence design. CA to CA at 6.0 A, any one hotspot a pass."},
            {"tool": "mpnn",
             "params": {"num_seqs": "8", "temp": "0.2", "soluble": "true"},
             "note": "8 sequences per backbone, which is what opt_v2 samples before stage 2.6 picks "
                     "one of them."},
            {"tool": "filter_seqs",
             "params": {"best_per_backbone": "1", "max_aa_pct": "40", "aa": "A"},
             "note": "Stage 2.6 itself: the best global_score per backbone. The composition limit is "
                     "the same one opt_v2 applies later, moved up because it is free here."},
            {"tool": "alphafast",
             "params": {"num_samples": "5"},
             "note": "The predictor opt_v2 recommends: about 2.5 times faster than AF3 with the "
                     "target MSA already cached. Without a cached MSA it is not faster than AF3."},
            {"tool": "filter_structures",
             "params": {"min_iptm": "0.70", "min_plddt": "70", "designed_chains": "B",
                        "rank_by": "iptm"},
             "note": "Stage 4.6 with its own numbers: ipTM >= 0.70 and mean binder pLDDT >= 70."},
        ],
        missing=[
            "ipSAE and pDockQ (opt_v2's ipsae_opt.py, which needs numpy) and the Ramachandran "
            "outlier check are not computed here. In opt_v2 those are report-only by default, with "
            "thresholds of 0, so this gate matches the default gate; the 60 curated binders were "
            "later re-validated at ipSAE >= 0.5 and pDockQ >= 0.5, and that pass is not here.",
            "No stage 4.7 monomer consistency (ESMFold2 of the binder alone, RMSD against the "
            "complex).",
            "No PLM_Sol solubility scoring and no sequence clustering before prediction.",
            "No 5 seeds x 5 samples re-validation of the survivors, which is how opt_v2 confirmed "
            "its curated set. This runs one seed.",
        ],
        source="pipeline_opt_v2's stage list and scripts: check_hotspot_contacts_opt.py (CA to CA, "
               "6.0 A, any hotspot), select_best_seq_opt.py (stage 2.6, best global_score), "
               "filter_af3_metrics_opt.py (stage 4.6, ipTM 0.70 and pLDDT 70), plus the "
               "--fixed-mode none and AlphaFast findings in its OPTIMIZATION_LOG.md.",
    ),
    Preset(
        name="bdark_validate",
        title="pipeline_bdark style (dual target, validation half)",
        summary="The AND-gate: one sequence set folded against TWO targets and ranked by its weaker "
                "side, which is the only question a dual-target binder can be asked. It starts from "
                "sequences that already exist, because bdark's generation is BindCraft's dual driver "
                "and that driver is not in this kit.",
        brief={},
        steps=[
            {"tool": "filter_seqs", "root": True,
             "params": {"best_per_backbone": "0", "max_aa_pct": "40", "aa": "A"},
             "note": "Reads a ProteinMPNN-format FASTA directory that already exists on the cluster, "
                     "which is what the dual driver writes. Record 0 of each file is the native and "
                     "is dropped downstream, exactly as bdark expects. Every design is kept "
                     "(best per backbone 0): here the AND-gate is the selection, not this step."},
            {"tool": "af3", "label": "primary",
             "params": {"num_samples": "5"},
             "note": "The primary target. With no backbone step upstream there is no target to read "
                     "from one, so this step needs its own target_pdb as well."},
            {"tool": "af3", "label": "secondary", "after": 0,
             "params": {"num_samples": "5"},
             "note": "The SAME sequences against the second target. It reads step 1, not the step "
                     "before it, so both sides fold an identical design set and the two columns are "
                     "comparable."},
            {"tool": "combine_targets", "after": [1, 2],
             "params": {"metric": "iptm", "min_weakest": "0.70"},
             "note": "min(ipTM_primary, ipTM_secondary) per design, and a design missing on either "
                     "side is incomplete and never passes. 0.70 on the weaker side is bdark's own "
                     "threshold."},
        ],
        needs=[
            {"stage": 0, "param": "in_dir",
             "why": "the directory of ProteinMPNN-format FASTA files to validate, as an absolute "
                    "path on the cluster. bdark's dual driver writes one per accepted trajectory, "
                    "and each record needs global_score=<n> in its header or it is skipped"},
            {"stage": 1, "param": "target_pdb",
             "why": "the PRIMARY target structure, absolute path on the cluster. The input builder "
                    "runs inside the job, so a local file would not be there yet"},
            {"stage": 2, "param": "target_pdb",
             "why": "the SECONDARY target structure, absolute cluster path. Without it this step "
                    "folds against the primary target too and the AND-gate compares a design with "
                    "itself"},
        ],
        missing=[
            "The dual-target GENERATION is not here. bdark's binders come out of BindCraft's dual "
            "driver, which optimises one sequence by backpropagating through both AF2 multimers at "
            "once with an adaptive weakest-link weight, softmax(loss_i / T). This preset validates "
            "sequences; it does not produce them.",
            "No specificity control (bdark's stage 5 truncates the LOV2 Jalpha helix and re-ranks, "
            "never rejecting on it). That is a third prediction per design.",
            "No hotspot contact check on the predicted complexes (bdark's stage 4.5). "
            "filter_backbones measures contacts on backbones, not on predictions.",
            "BindCraft's own confidence is not used anywhere, which is deliberate: it correlated at "
            "about -0.11 with the AF3 outcome in bdark, so AF3 revalidates everything.",
        ],
        source="pipeline_bdark's stage list (0, 2.6, 3, 4, 4.5, 4.6, 4.6b, 5) and the ranking in its "
               "af3_metrics_combined.csv: weakest link by min() across targets, AND-gate on both "
               "sides, 0.70 the threshold its runs use.",
    ),
    Preset(
        name="quick_screen",
        title="quick look (no filters)",
        summary="Three steps and nothing dropped: backbones, sequences, one cheap fold of every one "
                "of them. For finding out whether a target and a contig behave at all, not for "
                "picking anything.",
        brief={"num_designs": 4, "binder_len": "60-100"},
        steps=[
            {"tool": "rfd3", "params": {"step_scale": "2.0", "gamma_0": "0.4"},
             "note": "Small on purpose: this is a smoke test of a setup, not a campaign."},
            {"tool": "mpnn", "params": {"num_seqs": "2", "temp": "0.2", "soluble": "true"},
             "note": "Two sequences per backbone."},
            {"tool": "esmfold2", "params": {"designed_chains": "B"},
             "note": "Every sequence is folded, because with four backbones a filter saves nothing "
                     "and would hide a setup problem behind an empty survivor list."},
        ],
        missing=[
            "No filters at all, by design. Nothing it produces is evidence about a binder: use it "
            "to find out that the target, the contig and the chain letters are right.",
        ],
        source="The same tools as plain_funnel with the filters taken out, which is what a first run "
               "against a new target should be.",
    ),
]

BY_NAME = {p.name: p for p in PRESETS}


def catalogue():
    return [p.as_dict() for p in PRESETS]


def get(name):
    return BY_NAME.get(name)


def expand(name, values, staging=None):
    """Turn a preset plus the user's brief into stages ready for `chain.plan_chain`.

    The work is `pipeline.build`, which is the point: a preset produces exactly the object the
    editor produces, so a preset the person then edits goes down the same path as one they built by
    hand. A value they typed always wins over one the preset suggested.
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
    steps, problems = [], []
    for i, s in enumerate(p.steps):
        tool = s["tool"]
        if tool not in REGISTRY:
            problems.append({"param": "tool", "stage": i, "code": "unknown_tool",
                             "severity": "error",
                             "message": "preset %s names %r, which is not a tool here"
                                        % (p.name, tool)})
            continue
        known = REGISTRY[tool].get("params") or {}
        steps.append({"tool": tool, "root": bool(s.get("root")), "label": s.get("label", ""),
                      "after": s.get("after"),
                      "params": {k: v for k, v in (s.get("params") or {}).items() if k in known}})
    if problems:
        return {"ok": False, "stages": [], "notes": [], "problems": problems, "preset": p.as_dict()}

    built = pipeline_mod.build({"brief": merged, "steps": steps}, staging=staging)
    notes = list(built["notes"])
    for i, s in enumerate(p.steps):
        if s.get("note"):
            notes.append({"stage": i, "tool": s["tool"], "message": s["note"]})
    for n in p.needs:
        notes.append({"stage": n["stage"], "tool": p.steps[n["stage"]]["tool"], "param": n["param"],
                      "message": "you have to supply this: %s" % n["why"]})
    return {"ok": built["ok"], "stages": built["stages"], "notes": notes,
            "problems": built["problems"], "preset": p.as_dict(), "steps": built["steps"]}


def dropped_params(name):
    """Preset parameters that no longer exist in the registry, so a stale preset is visible.

    Worth keeping even though `expand` already filters them out: a renamed adapter parameter would
    otherwise make a preset silently stop setting something it was written to set, and the test for
    this is what catches that.
    """
    p = get(name)
    out = []
    for s in (p.steps if p else []):
        known = REGISTRY.get(s["tool"], {}).get("params") or {}
        for k in (s.get("params") or {}):
            if k not in known:
                out.append((s["tool"], k))
    return out

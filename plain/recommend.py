"""Problem -> tool routes. Edit PROBLEMS as experience accumulates; `launch.py recommend` prints it.

A route is an ordered list of tools; each step's output feeds the next by hand for now (no DAG runner yet).
Rationales come from results already observed in the lab's earlier work (see CLAUDE.md), not from benchmarks
run in this repo.
"""
from .registry import REGISTRY

PROBLEMS = {
    "binder": dict(
        description="De novo binder against a target protein (single target).",
        routes=[
            dict(name="all-in-one", steps=["bindcraft", "alphafast"],
                 why="BindCraft v1 gives backbone+sequence+its own filters; re-fold accepted designs with "
                     "AlphaFast because BindCraft's own confidence correlated poorly (~-0.11) with AF3 outcome."),
            dict(name="diffusion", steps=["rfd3", "mpnn", "esmfold2", "alphafast"],
                 why="RFD3 backbones (atom-level hotspots), MPNN sequences, cheap ESMFold2 screen, AF3-class "
                     "validation on survivors. Use mpnn fixed-mode none to avoid the ~50% Ala failure mode."),
            dict(name="rfd4", steps=["rfd4", "mpnn", "esmfold2", "alphafast"],
                 why="RFD4-Proteina co-designs sequence and structure, so its own sequences can go straight to "
                     "ESMFold2/AF3; MPNN is optional (inverse_folding mode is the in-model equivalent). Preprint; "
                     "no lab result yet, so run it as one arm next to rfd3/bindcraft."),
            dict(name="diffusion-v1", steps=["rfd1", "mpnn", "alphafast"],
                 why="Simpler/older sampler; fewer knobs, more validated."),
            dict(name="refine-hit", steps=["optimize_mpnn", "alphafast"],
                 why="For a binder that ALREADY passed your gates: redesign only its interface with SolubleMPNN, re-predict "
                     "against every target, and let the monitor steer toward settings that beat the parent. Improves a "
                     "hit; it does not find new ones. Live-untested: start with one round on one binder."),
            dict(name="vary", steps=["raygun", "alphafast"],
                 why="Sequence-only variants of one template binder (length, indels, substitutions, ranked by PLL). Not "
                     "target-aware, so everything must be re-predicted against the target; treat it as a candidate pool, "
                     "not as optimisation."),
            dict(name="evolve", steps=["evopro", "alphafast"],
                 why="Optimise an EXISTING binder (or a few starting sequences) with a genetic algorithm over AF2 + "
                     "MPNN, with multi-term and multistate scores. Not a generator: it needs starting sequences. "
                     "Validated in one PNAS case (PD-L1 masking domains); re-fold the winners with AlphaFast."),
        ]),
    "motif_scaffold": dict(
        description="Scaffold a functional motif / fixed region in a new fold.",
        routes=[
            dict(name="rfd3", steps=["rfd3", "mpnn", "esmfold2", "alphafast"],
                 why="RFD3 lets you fix atoms per segment (ALL/BKBN/TIP)."),
            dict(name="rfd1", steps=["rfd1", "mpnn", "alphafast"], why="Classic RFdiffusion motif scaffolding."),
            dict(name="rfd4", steps=["rfd4", "esmfold2", "alphafast"], why="Motif/enzyme conditioning is native in RFD4-Proteina (annotated CIF)."),
        ]),
    "redesign": dict(
        description="Re-sequence an existing structure, optionally at chosen positions.",
        routes=[dict(name="mpnn", steps=["mpnn", "esmfold2", "alphafast"],
                     why="Fixed backbone: MPNN (soluble weights if solubility matters) then fold-check.")]),
    "screening": dict(
        description="Many sequences, need a fast first-pass fold check.",
        routes=[dict(name="two-tier", steps=["esmfold2", "alphafast"],
                     why="ESMFold2 is MSA-free and fast; send only survivors to AlphaFast/AF3.")]),
    "complex_validation": dict(
        description="Validate a designed complex with an independent predictor.",
        routes=[dict(name="alphafast", steps=["alphafast"], why="~2.5x faster than AF3 with cached MSA."),
                dict(name="af3", steps=["af3"], why="Reference implementation; slower (jackhmmer).")]),
    "monomer": dict(
        description="Fold a single chain (sanity check that a binder folds alone).",
        routes=[dict(name="esmfold2", steps=["esmfold2"], why="Fast, MSA-free; single-chain ipTM is None.")]),
    "small_molecule_binder": dict(
        description="Protein around a ligand.",
        routes=[dict(name="rfd3+boltz", steps=["rfd3", "mpnn", "boltz"],
                     why="RFD3 handles ligands and Boltz takes ligands natively in its YAML input."),
                dict(name="rfd3+rfaa", steps=["rfd3", "mpnn", "rfaa"],
                     why="RoseTTAFold-AA is installed but its conda env does not exist yet.")]),
    "affinity": dict(
        description="Estimate binding affinity, not just a confidence score.",
        routes=[dict(name="boltz2-aff", steps=["boltz"],
                     why="Boltz-2 has an affinity head; boltz2_aff.ckpt is on the cluster. "
                         "Untested here, and affinity prediction is far less reliable than a pose score.")]),
    "gradient_design": dict(
        description="Design by gradient descent through a structure model, with custom losses.",
        routes=[dict(name="mosaic", steps=["mosaic", "alphafast"],
                     why="Mosaic composes losses over Boltz/ESMFold2/AF2 in JAX; you write the loss script. "
                         "Always re-validate with an independent predictor."),
                dict(name="colabdesign", steps=["colabdesign", "alphafast"],
                     why="AF2-based hallucination/fixbb; the route BindCraft itself is built on."),
                dict(name="boltzgen", steps=["boltzgen", "alphafast"],
                     why="BoltzGen's own binder-design CLI. Flags not validated here.")]),
    "clustering": dict(
        description="Deduplicate or cluster a sequence set.",
        routes=[dict(name="mmseqs", steps=["mmseqs2"], why="easy-cluster; fast and the usual choice."),
                dict(name="cdhit", steps=["cdhit"], why="Classic identity clustering.")]),
    "novelty_check": dict(
        description="Screen single-chain designs for the competition's novelty level (1 known .. 4 de novo) before submitting.",
        routes=[dict(name="novelty", steps=["novelty"],
                     why="Third-party approximation of Adaptyv's scorer (MMseqs2 + ESMFold v1 + Foldseek). Agreement with the real "
                         "score is only partly characterised upstream (~18% of its level-3 calls differed), so use it to drop "
                         "obvious level 1-2 designs, not to rank. Score the binder sequence alone.")]),
    "stability": dict(
        description="Rank designs by predicted stability.",
        routes=[dict(name="abstab", steps=["abstab"], why="Needs its conda env + HuggingFace weights first."),
                dict(name="foldx", steps=["foldx"], why="Only a .zip on the cluster; needs unpacking + licence.")]),
}


def describe(problem):
    if problem not in PROBLEMS:
        raise SystemExit("unknown problem '%s'. Choices: %s" % (problem, ", ".join(sorted(PROBLEMS))))
    p = PROBLEMS[problem]
    out = ["%s: %s" % (problem, p["description"])]
    for r in p["routes"]:
        marks = []
        for s in r["steps"]:
            wired = REGISTRY.get(s, {}).get("wired", False)
            marks.append(s if wired else s + "(NOT WIRED)")
        out.append("  - %s: %s\n      %s" % (r["name"], " -> ".join(marks), r["why"]))
    return "\n".join(out)

"""Chained runs: several tools, each job starting when the one it depends on has finished.

A funnel in this lab is always the same shape. Something makes backbones, ProteinMPNN writes
sequences for them, a structure predictor folds those sequences against the target, and something
scores the result. Running it by hand means waiting for each job, finding its output directory,
converting it into the next tool's input format, and typing the next command. The waiting is what
SLURM job dependencies are for, and the converting is what gets done wrongly at two in the morning.

What a chain is here:

- a LIST of stages, each one tool, each with its own run directory, its own sbatch script and its
  own job. Nothing is merged into one giant job: a failure stops the chain at the stage that failed,
  and every stage is still a normal run that the Runs tab shows and the log tab tails.
- every stage after the first names the stage it follows (`after`, the previous one by default), so
  a chain is not forced to be a straight line. Two predictors can follow one sequence stage, which
  is how a dual-target check is expressed.
- `--dependency=afterok:<job id>` on the sbatch, so a stage never starts if what it needs failed.
  An AND-gate stage names BOTH its parents (`afterok:A:B`), because a gate that ran after one side
  failed would rank one target and present it as a weakest link.
  The dependency is passed to sbatch, not written into the script, because the job id does not
  exist yet when the script is rendered and reviewed.

The links are explicit, never guessed. `LINKS` holds one entry per pair of tools that can actually
hand work over, and each entry says which parameter it fills, what it fills it with, and which
conversion has to run first. A pair that is not in the table cannot be chained, and the reason is
`WHY_NOT`: a missing link is a design decision here, not an oversight.

Two conversions exist, both in `scripts/` and both pushed to the cluster by `launch.py push`:

    rfd3_to_pdb.py      mmCIF (RFD3, RFD4) -> PDB with the target as chain A and the binder as B
    make_af3_inputs.py  ProteinMPNN FASTA  -> the AF3 JSON layout, target read from the backbone

Stdlib only.
"""
import copy
from pathlib import Path
from shlex import quote as q

from . import core, plan as planning
from .registry import MULTI_INPUT, REGISTRY

#: Where the conversions live once `launch.py push` has run. A chain that needs one checks for it.
SCRIPTS = "$PLAIN_REPO/scripts"

#: A python for the conversions. They are stdlib only, so the lab venv is a convenience and the
#: node's own python3 is a perfectly good fallback. Written once at the top of a stage that needs it.
_PY_LINES = [
    'PLAIN_PY=%s/bin/python',
    '[ -x "$PLAIN_PY" ] || PLAIN_PY=$(command -v python3 || command -v python)',
    '[ -n "$PLAIN_PY" ] || { echo "no python found for the conversion step"; exit 1; }',
]


class Link(object):
    """How one tool's output becomes the next tool's input."""

    def __init__(self, param, note, source=None, prelude=None, defaults=None, needs_push=False,
                 creates=None):
        self.param = param              # the parameter of the FOLLOWING tool that gets filled
        self.note = note                # one sentence, shown in the form
        self.source = source            # (prev, prev_dir, run_dir) -> the value for that parameter
        self.prelude = prelude          # (prev, prev_dir, run_dir, prof) -> bash lines, or None
        # Other parameters a chained stage should start with. A callable (prev -> dict) when a
        # default depends on the stage before: ESMFold2 has to be told which chain was designed, and
        # the answer is whatever ProteinMPNN was asked to design, not a constant.
        self.defaults = defaults or {}
        self.needs_push = needs_push    # the stage runs something out of $PLAIN_REPO/scripts
        self.creates = creates          # True when the value is a path this stage creates itself


def _py(prof):
    return [_PY_LINES[0] % prof["runtime"]["main_venv"]] + _PY_LINES[1:]


def _fail(what):
    """A conversion that fails must stop the stage. Without this the next tool runs on an empty
    directory, exits 0, and the chain ends with a run that produced nothing and looks fine."""
    return '|| { echo "%s"; exit 1; }' % what


def _cif_to_pdb(in_dir, patterns):
    def prelude(prev, prev_dir, run_dir, prof, ctx):
        dest = run_dir + "/inputs/backbones"
        return _py(prof) + [
            "mkdir -p %s" % q(dest),
            '"$PLAIN_PY" %s/rfd3_to_pdb.py --in-dir %s --out-dir %s --pattern %s %s'
            % (SCRIPTS, q(in_dir(prev_dir)), q(dest), q(patterns),
               _fail("no backbone could be converted, so there is nothing to design sequences for")),
        ]
    return prelude


def _backbones(prev, prev_dir, run_dir, ctx):
    return run_dir + "/inputs/backbones"


def _upstream(ctx, tools):
    """The nearest stage at or before this one whose tool is in `tools`, walking back along `after`.

    This is what lets a FILTER sit in the middle of a chain without every link having to know about
    it. The sequences a predictor folds come from ProteinMPNN whether or not `filter_seqs` ran in
    between, and so does the answer to "which chain was designed" and "which backbones was it
    designed on". Walking back for that is honest; copying those two facts into the filter stage so
    the next link can read them there would be a second place for them to be wrong.
    """
    stages, i = ctx["stages"], ctx.get("after")
    seen = 0
    while i is not None and seen < 32:
        st = stages[i] if isinstance(i, int) else None
        if st is None:
            return None
        if st.get("tool") in tools:
            return st
        after = st.get("after")
        i = after[0] if isinstance(after, (list, tuple)) and after else after
        seen += 1
    return None


def _designed_chains_value(ctx, default="B"):
    src = _upstream(ctx, ("mpnn",))
    return ((src or {}).get("params") or {}).get("chains", default).replace(" ", "")


def _af3_inputs_prelude(prev, prev_dir, run_dir, prof, ctx):
    """ProteinMPNN FASTA -> AF3 JSON, with the target read from the backbones MPNN designed on.

    `filter_seqs` writes its survivors in ProteinMPNN's own layout, under `out/seqs`, which is why
    this one prelude serves both: the fasta directory is the same relative path either way, and the
    backbone directory and designed chain come from the mpnn stage upstream of whichever it is.
    """
    dest = run_dir + "/inputs/af3_in"
    mpnn_stage = _upstream(ctx, ("mpnn",)) or prev
    params = mpnn_stage.get("params") or {}
    own = (ctx["stages"][ctx["index"]].get("params") or {})
    pdb_dir = params.get("pdb", "")
    design = params.get("chains", "B").replace(" ", "")
    cmd = ('"$PLAIN_PY" %s/make_af3_inputs.py --fasta-dir %s --out-dir %s --design-chains %s'
           % (SCRIPTS, q(prev_dir + "/out/seqs"), q(dest), q(design)))
    if own.get("target_pdb"):
        # A SECOND target: the same sequences folded against a structure that has no backbone in
        # this run. This is the dual-target case, and it is explicit for a reason: without it the
        # second predictor would be handed the first target's backbones and would quietly answer
        # the first question twice.
        #
        # The file may be LOCAL, which is how every target starts. `prepare_files` uploads it to
        # `<run>/inputs/<basename>` at submit time, but that happens after this prelude is
        # rendered, so the remote name is asked for here instead of being guessed. Before this, a
        # local target rendered a path that does not exist on the cluster and the job failed inside
        # the input builder, minutes in, for a reason that looked like a missing file.
        target = str(own["target_pdb"])
        if not target.startswith("/") and Path(target).exists():
            target = core.remote_input_path(run_dir, target)
        cmd += " --target-pdb %s --target-chain %s" % (q(target),
                                                       q(str(own.get("target_chain", "A"))))
    elif pdb_dir:
        # The target sequence comes from the backbone each sequence was designed on, so a FASTA can
        # never be paired with the wrong target. Without a backbone directory there is no target at
        # all, and the predictor would fold the binder alone: that is why the flag is conditional.
        cmd += " --pdb-dir %s --target-chain A" % q(pdb_dir)
    return _py(prof) + [
        "mkdir -p %s" % q(dest),
        cmd + " " + _fail("the sequences could not be turned into predictor inputs"),
    ]


def _af3_in(prev, prev_dir, run_dir, ctx):
    return run_dir + "/inputs/af3_in"


#: Parameters that a stage takes but its ADAPTER never reads, because the CHAIN reads them: they
#: change the input-building prelude rather than the tool's own command line. There is exactly one
#: pair of them, and naming it here is the price of that: a schema entry no adapter reads is
#: otherwise indistinguishable from a field that silently does nothing, which is what
#: `tests/unit/test_schema.py` is there to catch.
CHAIN_PARAMS = {t: ("target_pdb", "target_chain") for t in ("af3", "alphafast", "esmfold2")}

_PREDICTORS = ("af3", "alphafast", "esmfold2")
_GENERATORS = ("rfd1", "rfd3", "rfd4")

LINKS = {}


def _designed_chains(prev):
    """ESMFold2 needs to know which chain is the designed one, and its own default is A.

    In a chain the designed chain is whatever ProteinMPNN was given (B after any of the generators),
    so leaving the default alone would mark the TARGET as designed, and the per-chain metrics would
    be reported for the wrong chain. AF3 and AlphaFast do not take this parameter.
    """
    return {"designed_chains": (prev.get("params") or {}).get("chains", "B").replace(" ", "")}


# --- sequences -> a predictor, from mpnn directly or through the sequence filter ---------------
for _src in ("mpnn", "filter_seqs"):
    for _pred in _PREDICTORS:
        LINKS[(_src, _pred)] = Link(
            "inputs",
            ("the sequences %s kept are turned into %s inputs inside this job, with the target read "
             "from the backbone each sequence was designed on" % (_src, _pred))
            if _src == "filter_seqs" else
            ("the sequences ProteinMPNN wrote are turned into %s inputs inside this job, with the "
             "target read from the backbone each sequence was designed on" % _pred),
            source=_af3_in, prelude=_af3_inputs_prelude, needs_push=True, creates=True,
            defaults=_designed_chains if _pred == "esmfold2" else None)

# --- generators -> the backbone filter, and the filter -> mpnn ---------------------------------
LINKS[("rfd1", "filter_backbones")] = Link(
    "in_dir", "the filter reads every .pdb in the previous run's output directory",
    source=lambda prev, prev_dir, run_dir, ctx: prev_dir + "/out",
    defaults=lambda prev: {"hotspots": (prev.get("params") or {}).get("hotspots", "")
                           .replace("[", "").replace("]", "")})

LINKS[("rfd3", "filter_backbones")] = Link(
    "in_dir", "RFD3 writes gzipped mmCIF, so the backbones are converted to PDB first (target A, "
              "binder B, renumbered from 1) and the filter measures contacts on those same files",
    source=_backbones, prelude=_cif_to_pdb(lambda d: d + "/out", "*.cif.gz,*.cif"),
    needs_push=True, creates=True)

LINKS[("rfd4", "filter_backbones")] = Link(
    "in_dir", "RFD4 writes mmCIF, so the backbones are converted to PDB first (target A, binder B) "
              "and the filter measures contacts on those same files",
    source=_backbones,
    prelude=_cif_to_pdb(lambda d: d + "/out/rfd4/inference_samples", "*_generated.cif,*.cif"),
    defaults=lambda prev: {"hotspots": (prev.get("params") or {}).get("hotspots", "")},
    needs_push=True, creates=True)

LINKS[("filter_backbones", "mpnn")] = Link(
    "pdb", "ProteinMPNN reads the backbones that passed the hotspot check, in keep/",
    source=lambda prev, prev_dir, run_dir, ctx: prev_dir + "/out/keep",
    defaults=lambda prev: {"chains": (prev.get("params") or {}).get("binder_chain", "B")})

# --- generators -> mpnn directly (no filter in between) ----------------------------------------
LINKS[("rfd1", "mpnn")] = Link(
    "pdb", "ProteinMPNN reads every .pdb in the previous run's output directory",
    source=lambda prev, prev_dir, run_dir, ctx: prev_dir + "/out",
    defaults={"chains": "B"})

LINKS[("rfd3", "mpnn")] = Link(
    "pdb", "RFD3 writes gzipped mmCIF and ProteinMPNN reads PDB, so the backbones are converted "
           "first: the target becomes chain A and the binder chain B, renumbered from 1",
    source=_backbones, prelude=_cif_to_pdb(lambda d: d + "/out", "*.cif.gz,*.cif"),
    defaults={"chains": "B"}, needs_push=True, creates=True)

LINKS[("rfd4", "mpnn")] = Link(
    "pdb", "RFD4 writes mmCIF, so the backbones are converted first: the target becomes chain A and "
           "the binder chain B, renumbered from 1",
    source=_backbones,
    prelude=_cif_to_pdb(lambda d: d + "/out/rfd4/inference_samples", "*_generated.cif,*.cif"),
    defaults={"chains": "B"}, needs_push=True, creates=True)

# --- mpnn -> the sequence filter ---------------------------------------------------------------
LINKS[("mpnn", "filter_seqs")] = Link(
    "in_dir", "the filter reads the FASTA files ProteinMPNN wrote, one per backbone",
    source=lambda prev, prev_dir, run_dir, ctx: prev_dir + "/out/seqs")

# --- a predictor -> the confidence gate, and the gate -> a second predictor --------------------
def _pred_inputs_dir(prev):
    """The predictor's own input directory, so the gate can re-emit the survivors' inputs.

    Without it the gate still filters, but `keep_inputs/` stays empty and a second predictor stage
    has nothing to read. That is the whole point of a two-predictor funnel, so the link fills it.
    """
    return {"inputs_dir": (prev.get("params") or {}).get("inputs", "")}


for _pred in _PREDICTORS:
    LINKS[(_pred, "filter_structures")] = Link(
        "in_dir", "the gate reads the predictions in the previous run's output directory, skipping "
                  "the seed-*/ copies of the same model",
        source=lambda prev, prev_dir, run_dir, ctx: prev_dir + "/out",
        defaults=_pred_inputs_dir)
    LINKS[("filter_structures", _pred)] = Link(
        "inputs", "%s folds exactly the designs that passed the gate: the gate copies their input "
                  "JSONs into keep_inputs/, so nothing is re-screened and nothing is rebuilt" % _pred,
        source=lambda prev, prev_dir, run_dir, ctx: prev_dir + "/out/keep_inputs",
        defaults=(lambda prev: {"designed_chains": (prev.get("params") or {})
                                .get("designed_chains", "B")}) if _pred == "esmfold2" else None)
    LINKS[(_pred, "combine_targets")] = Link(
        "dirs", "the AND-gate reads this target's predictions; give it one predictor stage per "
                "target and it ranks every design by its weakest side",
        source=lambda prev, prev_dir, run_dir, ctx: prev_dir + "/out")

#: Why a pair that looks obvious is not chainable. Shown in the UI, because "it is not offered" and
#: "it is offered and quietly does nothing" are very different things to the person using it.
WHY_NOT = {
    ("bindcraft", "mpnn"):
        "BindCraft writes its designs to the design_path inside its own settings file, not to this "
        "run's output directory, so a chain cannot know where they are. Run it, then start a second "
        "chain from that directory.",
    ("bindcraft", "filter_backbones"):
        "same reason as bindcraft -> mpnn: its designs are not in this run's output directory. It "
        "also runs its own AF2 filters already, so what it accepts is not an unfiltered pool.",
    ("boltzgen", "mpnn"):
        "BoltzGen's output layout depends on the protocol it was given, and this kit has only run "
        "one of them.",
    ("af3", "pyrosetta"):
        "pyrosetta here runs a script you write, so what it should read is a decision in that "
        "script. Point it at the predictor's output directory yourself.",
    ("mpnn", "novelty"):
        "the novelty scorer takes one FASTA of binder sequences, and ProteinMPNN writes one file "
        "per backbone with the native sequence as the first record. Joining them is a filter this "
        "kit does not have yet.",
    ("filter_structures", "combine_targets"):
        "the AND-gate compares the same design across targets, so it has to read the predictions "
        "themselves, not a per-target survivor list. Gating each side first would also mean a "
        "design is dropped for failing ONE target, which is exactly what the weakest-link ranking "
        "is there to express instead. Point combine_targets at the predictor stages.",
    ("combine_targets", "af3"):
        "combine_targets is terminal: it writes a table for a person to read. Re-folding its "
        "survivors means starting a new chain from the sequences it named.",
}


def followers(tool):
    """Tools that can be chained after `tool`, in catalogue order."""
    return sorted(t for (frm, t) in LINKS if frm == tool)


def sources(tool):
    """Tools `tool` can be chained after."""
    return sorted(frm for (frm, t) in LINKS if t == tool)


def link_for(prev_tool, tool):
    return LINKS.get((prev_tool, tool))


def why_not(prev_tool, tool):
    if (prev_tool, tool) in WHY_NOT:
        return WHY_NOT[(prev_tool, tool)]
    if prev_tool == tool:
        return "a stage cannot follow itself"
    return ("nothing in this kit converts %s output into %s input. Add a link in plain/chain.py "
            "when there is a conversion that has actually been run." % (prev_tool, tool))


#: Tools whose empty result must stop a chain that has a stage after them. They all write a
#: directory of survivors, so a stage reading one of these would start on an empty directory and
#: either fold nothing and exit 0, or fail with a message about the wrong thing.
#:
#: `combine_targets` is listed for what it does, not for today's graph: `followers("combine_targets")`
#: is empty, so no legal chain puts a stage after it and `wire` never sets the flag for it. It is
#: inert on purpose rather than by accident, and it is the AND-gate, which is exactly the stage a
#: later link would want to read. Passing `fail_if_empty=true` to it by hand works today; a reader
#: who tests the automatic path and sees nothing happen is looking at a missing link, not a bug.
STOPS_THE_CHAIN_WHEN_EMPTY = ("filter_backbones", "filter_seqs", "filter_structures",
                              "combine_targets")


def _after_list(st):
    """A stage's parents as a list, whatever shape `after` was given in."""
    if st.get("root"):
        return []
    a = st.get("after")
    if a is None:
        return []
    return [int(x) for x in a] if isinstance(a, (list, tuple)) else [int(a)]


def normalise(stages):
    """Fill in `after` (the previous stage by default) and check the shape of a chain.

    Returns (stages, problems). A problem here is about the chain itself, not about a tool's
    parameters, and it is returned rather than raised so a form can show all of them at once.

    One stage kind takes SEVERAL parents: `combine_targets`, because an AND-gate compares the same
    design across targets and a chain with one predictor has no gate to apply. Its `after` may be a
    list; for every other stage a list is refused rather than quietly reduced to its first element,
    which would run a job that looks right and answers a different question.
    """
    out, problems = [], []
    for i, st in enumerate(stages or []):
        s = copy.deepcopy(dict(st))
        s["index"] = i
        s["params"] = dict(s.get("params") or {})
        s["overrides"] = dict(s.get("overrides") or {})
        tool = s.get("tool")
        if not tool or tool not in REGISTRY:
            problems.append({"param": "tool", "stage": i, "code": "unknown_tool",
                             "message": "stage %d: %r is not a tool in this kit" % (i + 1, tool),
                             "severity": "error"})
            out.append(s)
            continue
        multi = tool in MULTI_INPUT
        if i == 0:
            s["after"] = None
            if multi:
                problems.append({"param": "after", "stage": i, "code": "needs_parents",
                                 "message": "stage 1 cannot be %s: it reads other stages, so it "
                                            "needs at least two of them before it" % tool,
                                 "severity": "error"})
            out.append(s)
            continue
        if s.get("root"):
            # A ROOT stage takes its input from a directory that already exists on the cluster
            # instead of from an earlier stage. Two things need it: a dual-target chain, whose
            # second predictor folds the same sequences against a target with no backbone in this
            # run, and restarting half way down a funnel from the outputs of one that already ran.
            # It is opt-in per stage, because a stage that silently stopped being chained would run
            # on whatever its parameters happened to say.
            s["after"] = None
            out.append(s)
            continue
        parents = _after_list(s) or [i - 1]
        if not multi and len(parents) > 1:
            problems.append({"param": "after", "stage": i, "code": "one_parent_only",
                             "message": "stage %d (%s) takes its input from one stage, not %d. Only "
                                        "%s reads several." % (i + 1, tool, len(parents),
                                                               " and ".join(MULTI_INPUT) or "no tool"),
                             "severity": "error"})
            parents = parents[:1]
        if multi and len(set(parents)) < 2:
            problems.append({"param": "after", "stage": i, "code": "needs_parents",
                             "message": "stage %d (%s) is an AND-gate: it needs at least two "
                                        "predictor stages, one per target. With one it would "
                                        "report a ranking it already had."
                                        % (i + 1, tool), "severity": "error"})
        if multi and len(set(parents)) >= 2:
            kinds = sorted({(stages[a] or {}).get("tool") for a in parents if 0 <= a < i})
            if len(kinds) > 1:
                problems.append({"param": "after", "stage": i, "code": "mixed_predictors",
                                 "message": "stage %d (%s) would compare %s against each other. min() across DIFFERENT predictors measures the predictor and not the weaker target: this kit's ESMFold2 writes a complex ipTM of 0.20 to 0.47 where AF3 writes 0.7 to 0.9 for the same complex, so the weakest side would be the ESMFold2 one every time and the other target would stop being measured at all. Fold every target with the same predictor."
                                            % (i + 1, tool, " and ".join(kinds)),
                                 "severity": "error"})

        bad = [a for a in parents if not (0 <= a < i)]
        if bad:
            problems.append({"param": "after", "stage": i, "code": "bad_after",
                             "message": "stage %d can only follow a stage before it" % (i + 1),
                             "severity": "error"})
            parents = [a for a in parents if 0 <= a < i] or [i - 1]
        for a in parents:
            prev = (stages[a] or {}).get("tool")
            if not link_for(prev, tool):
                problems.append({"param": "tool", "stage": i, "code": "no_link",
                                 "message": "stage %d: %s cannot take over from %s. %s"
                                            % (i + 1, tool, prev, why_not(prev, tool)),
                                 "severity": "error"})
        s["after"] = parents if multi else parents[0]
        out.append(s)
    if not out:
        problems.append({"param": "tool", "stage": 0, "code": "empty",
                         "message": "a run needs at least one stage", "severity": "error"})
    return out, problems


def stage_label(stages, index):
    """The short name a stage is known by inside an AND-gate column, e.g. `s2_af3`.

    A label out of the pipeline (`primary`, `secondary`) wins when there is one, because the column
    header in `combined.tsv` is what somebody reads months later.
    """
    st = stages[index] or {}
    lab = str(st.get("label") or "").strip()
    if lab:
        return lab.replace("=", "_").replace(" ", "_")
    return "s%d_%s" % (index + 1, st.get("tool", "stage"))


def wire(stages, run_dirs, prof):
    """Fill every chained stage's input parameter and give it the conversion it needs.

    `run_dirs` is one run directory per stage, in order, already decided by the caller: a stage's
    own directory is part of what its conversion writes into, so it has to exist as a string before
    the script is rendered.

    Returns (stages, info) with the parameters patched in place and `info` carrying, per stage, what
    was filled, the bash the conversion added, and the paths that do not exist yet because an
    earlier stage creates them. That last list is what keeps a plan honest: a check that says
    "missing" for a directory stage 1 is about to write is noise, and noise is what gets ignored.
    """
    stages = [dict(s) for s in stages]
    # A filter's exit code is not a verdict on the science, it is about whether anything downstream
    # has to be stopped, and only the chain knows that. So the chain is what says it. Without this,
    # the last stage of a funnel reports FAILED for the ordinary outcome of finding nothing, which
    # is how opt_v2's own gate came back FAILED on 2026-11-22 after doing its job correctly.
    depended_on = set()
    for s in stages:
        depended_on.update(_after_list(s))
    for i, s in enumerate(stages):
        if s.get("tool") in STOPS_THE_CHAIN_WHEN_EMPTY and i in depended_on:
            s["params"] = dict(s.get("params") or {})
            s["params"].setdefault("fail_if_empty", "true")
    info = []
    for i, s in enumerate(stages):
        entry = {"stage": i, "tool": s.get("tool"), "after": s.get("after"), "filled": None,
                 "prelude": [], "pending": {}, "note": "", "needs_push": False}
        parents = _after_list(s)
        if not parents:
            info.append(entry)
            continue
        s["params"] = dict(s.get("params") or {})
        run_dir = run_dirs[i]
        values, notes, pushes = [], [], False
        for a in parents:
            prev = stages[a]
            link = link_for(prev.get("tool"), s.get("tool"))
            if not link:
                continue
            prev_dir = run_dirs[a]
            ctx = {"stages": stages, "run_dirs": run_dirs, "index": i, "after": a}
            value = link.source(prev, prev_dir, run_dir, ctx)
            defaults = link.defaults(prev) if callable(link.defaults) else link.defaults
            for k, v in (defaults or {}).items():
                if v in (None, ""):
                    continue
                s["params"].setdefault(k, v)
                if isinstance(v, str) and v.startswith(prev_dir + "/"):
                    # A default can be a path, and one of them is: the confidence gate takes the
                    # previous predictor's own input directory as `inputs_dir`, and that stage
                    # builds it when it runs. Anything under an earlier stage's run directory is by
                    # definition produced by this chain, so it has to be marked pending here too,
                    # or a correct chain plans as broken over a path that is SUPPOSED not to exist.
                    entry["pending"][v] = "stage %d creates it when it starts" % (a + 1)
            values.append((stage_label(stages, a), value, a, link))
            notes.append(link.note)
            pushes = pushes or link.needs_push
            if link.prelude:
                entry["prelude"] += link.prelude(prev, prev_dir, run_dir, prof, ctx)
            # Both of these are created later: the one this stage's own conversion writes, and the
            # previous stage's output directory, which does not exist until that job has run.
            if link.creates:
                entry["pending"][value] = ("stage %d writes it, from what stage %d produces"
                                           % (i + 1, a + 1))
            else:
                entry["pending"][value] = "stage %d produces it" % (a + 1)
            entry["pending"][prev_dir] = "stage %d creates it when it starts" % (a + 1)
        if not values:
            info.append(entry)
            continue
        param = values[0][3].param
        if len(values) > 1:
            # Several parents: one LABEL=PATH per target, in parent order, which is the order the
            # AND-gate's columns come out in.
            filled = " ".join("%s=%s" % (lab, val) for lab, val, _a, _l in values)
        else:
            filled = values[0][1]
        s["params"][param] = filled
        entry.update(filled={"param": param, "value": filled}, note="; ".join(dict.fromkeys(notes)),
                     needs_push=pushes)
        info.append(entry)
    return stages, info


def plan_chain(stages, prof, transport, label=None, health=None, runs=None):
    """Plan every stage of a chain, in order, with each one wired to the stage it follows.

    One ssh round trip per stage: the preconditions of stage 3 depend on choices made for stage 2,
    so they cannot be batched into one call without rebuilding the whole check script. A chain is
    three or four stages, so this is three or four round trips, once, before anything is submitted.

    Returns a dict with a per-stage plan, each carrying its own `plan_token`, plus the chain's own
    shape. Nothing is submitted and nothing is written.
    """
    stages, problems = normalise(stages)
    if any(p["severity"] == "error" for p in problems):
        return {"ok": False, "stages": [], "problems": problems, "submitted": False}
    # Every stage needs its id BEFORE its script is rendered, because a conversion writes into the
    # stage's own directory. The stage number is part of the label so that two stages of the same
    # tool, planned in the same second, cannot be given the same run id.
    base = prof["runs"]["base_dir"].rstrip("/")
    run_ids, run_dirs = [], []
    for i, s in enumerate(stages):
        tag = "%ss%d" % ((label + "_") if label else "", i + 1)
        run_ids.append(core.new_run_id(s["tool"], tag))
        run_dirs.append("%s/%s" % (base, run_ids[-1]))
    stages, info = wire(stages, run_dirs, prof)

    out = []
    for i, s in enumerate(stages):
        p = planning.plan(s["tool"], s["params"], prof, transport, overrides=s["overrides"],
                          health=health, runs=runs, run_id=run_ids[i],
                          pending=info[i]["pending"], prelude=info[i]["prelude"] or None)
        # `overrides` has to travel back out with the plan. `submit()` re-renders the script from
        # the STORED plan and compares it with the token, so a plan that forgot the SLURM overrides
        # it was rendered with re-renders a different script and is refused as "plan_changed". That
        # is the guard working correctly on a plan that lied about itself: every caller stores
        # `p.get("overrides")`, and before this there was nothing there to store.
        p = dict(p, stage=i, after=s["after"], link=info[i], params=dict(s["params"]),
                 overrides=dict(s["overrides"]))
        out.append(p)
    return {
        "ok": all(p["ok"] for p in out),
        "stages": out,
        "problems": problems,
        "needs_push": any(i["needs_push"] for i in info),
        "confirm_required": any(p["confirm_required"] for p in out),
        "submitted": False,
    }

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
from shlex import quote as q

from . import core, plan as planning
from .registry import REGISTRY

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
    def prelude(prev, prev_dir, run_dir, prof):
        dest = run_dir + "/inputs/backbones"
        return _py(prof) + [
            "mkdir -p %s" % q(dest),
            '"$PLAIN_PY" %s/rfd3_to_pdb.py --in-dir %s --out-dir %s --pattern %s %s'
            % (SCRIPTS, q(in_dir(prev_dir)), q(dest), q(patterns),
               _fail("no backbone could be converted, so there is nothing to design sequences for")),
        ]
    return prelude


def _backbones(prev, prev_dir, run_dir):
    return run_dir + "/inputs/backbones"


def _af3_inputs_prelude(prev, prev_dir, run_dir, prof):
    """ProteinMPNN FASTA -> AF3 JSON, with the target read from the backbones MPNN designed on."""
    dest = run_dir + "/inputs/af3_in"
    pdb_dir = (prev.get("params") or {}).get("pdb", "")
    design = (prev.get("params") or {}).get("chains", "B").replace(" ", "")
    cmd = ('"$PLAIN_PY" %s/make_af3_inputs.py --fasta-dir %s --out-dir %s --design-chains %s'
           % (SCRIPTS, q(prev_dir + "/out/seqs"), q(dest), q(design)))
    if pdb_dir:
        # The target sequence comes from the backbone each sequence was designed on, so a FASTA can
        # never be paired with the wrong target. Without a backbone directory there is no target at
        # all, and the predictor would fold the binder alone: that is why the flag is conditional.
        cmd += " --pdb-dir %s --target-chain A" % q(pdb_dir)
    return _py(prof) + [
        "mkdir -p %s" % q(dest),
        cmd + " " + _fail("the sequences could not be turned into predictor inputs"),
    ]


def _af3_in(prev, prev_dir, run_dir):
    return run_dir + "/inputs/af3_in"


_PREDICTORS = ("af3", "alphafast", "esmfold2")

LINKS = {}

def _designed_chains(prev):
    """ESMFold2 needs to know which chain is the designed one, and its own default is A.

    In a chain the designed chain is whatever ProteinMPNN was given (B after any of the generators),
    so leaving the default alone would mark the TARGET as designed, and the per-chain metrics would
    be reported for the wrong chain. AF3 and AlphaFast do not take this parameter.
    """
    return {"designed_chains": (prev.get("params") or {}).get("chains", "B").replace(" ", "")}


for _pred in _PREDICTORS:
    LINKS[("mpnn", _pred)] = Link(
        "inputs",
        "the sequences ProteinMPNN wrote are turned into %s inputs inside this job, with the target "
        "read from the backbone each sequence was designed on" % _pred,
        source=_af3_in, prelude=_af3_inputs_prelude, needs_push=True, creates=True,
        defaults=_designed_chains if _pred == "esmfold2" else None)

LINKS[("rfd1", "mpnn")] = Link(
    "pdb", "ProteinMPNN reads every .pdb in the previous run's output directory",
    source=lambda prev, prev_dir, run_dir: prev_dir + "/out",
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

#: Why a pair that looks obvious is not chainable. Shown in the UI, because "it is not offered" and
#: "it is offered and quietly does nothing" are very different things to the person using it.
WHY_NOT = {
    ("bindcraft", "mpnn"):
        "BindCraft writes its designs to the design_path inside its own settings file, not to this "
        "run's output directory, so a chain cannot know where they are. Run it, then start a second "
        "chain from that directory.",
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


def normalise(stages):
    """Fill in `after` (the previous stage by default) and check the shape of a chain.

    Returns (stages, problems). A problem here is about the chain itself, not about a tool's
    parameters, and it is returned rather than raised so a form can show all of them at once.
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
        if i == 0:
            s["after"] = None
        else:
            after = s.get("after")
            after = i - 1 if after is None else int(after)
            if not (0 <= after < i):
                problems.append({"param": "after", "stage": i, "code": "bad_after",
                                 "message": "stage %d can only follow a stage before it" % (i + 1),
                                 "severity": "error"})
                after = i - 1
            s["after"] = after
            prev = (stages[after] or {}).get("tool")
            if not link_for(prev, tool):
                problems.append({"param": "tool", "stage": i, "code": "no_link",
                                 "message": "stage %d: %s cannot take over from %s. %s"
                                            % (i + 1, tool, prev, why_not(prev, tool)),
                                 "severity": "error"})
        out.append(s)
    if not out:
        problems.append({"param": "tool", "stage": 0, "code": "empty",
                         "message": "a run needs at least one stage", "severity": "error"})
    return out, problems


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
    info = []
    for i, s in enumerate(stages):
        entry = {"stage": i, "tool": s.get("tool"), "after": s.get("after"), "filled": None,
                 "prelude": [], "pending": {}, "note": "", "needs_push": False}
        if s.get("after") is None:
            info.append(entry)
            continue
        prev = stages[s["after"]]
        link = link_for(prev.get("tool"), s.get("tool"))
        if not link:
            info.append(entry)
            continue
        prev_dir, run_dir = run_dirs[s["after"]], run_dirs[i]
        value = link.source(prev, prev_dir, run_dir)
        s["params"] = dict(s.get("params") or {})
        defaults = link.defaults(prev) if callable(link.defaults) else link.defaults
        for k, v in defaults.items():
            s["params"].setdefault(k, v)
        s["params"][link.param] = value
        entry.update(filled={"param": link.param, "value": value}, note=link.note,
                     needs_push=link.needs_push)
        if link.prelude:
            entry["prelude"] = link.prelude(prev, prev_dir, run_dir, prof)
        # Both of these are created later: the one this stage's own conversion writes, and the
        # previous stage's output directory, which does not exist until that job has run.
        if link.creates:
            entry["pending"][value] = ("stage %d writes it, from what stage %d produces"
                                       % (i + 1, s["after"] + 1))
        else:
            entry["pending"][value] = "stage %d produces it" % (s["after"] + 1)
        entry["pending"][prev_dir] = "stage %d creates it when it starts" % (s["after"] + 1)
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
        p = dict(p, stage=i, after=s["after"], link=info[i], params=dict(s["params"]))
        out.append(p)
    return {
        "ok": all(p["ok"] for p in out),
        "stages": out,
        "problems": problems,
        "needs_push": any(i["needs_push"] for i in info),
        "confirm_required": any(p["confirm_required"] for p in out),
        "submitted": False,
    }

"""Configuration: defaults, merging and validation. Standard library only.

A campaign is described by ONE JSON file. Only `binder` and `targets` are required; everything else has a default.
"""
import copy
import re

DEFAULTS = {
    "name": "opt",
    "binder": {
        "chain": "D",
        "sequence": None,        # required: the selected binder
        "structure": None,       # required: complex model (PDB/mmCIF) with the binder chain and the target chain(s); used to find the interface
    },
    # one entry per species/state the binder must work against. The objective is the weakest link across them.
    #   {"name": "human", "entities": [{"ids": ["A", "B", "C"], "sequence": "..."}]}
    "targets": [],
    "predictor": "af3",          # af3 | alphafast | esmfold2   (scores that exist for the predictor are the only ones used)
    "screen": {"predictor": None, "keep": 0},   # optional cheap pre-screen (e.g. esmfold2) before the final predictor
    "rounds": 5,                 # default budget; `extend` raises it, so a campaign can be run in as many sittings as you like
    "design": {
        "num_seqs": 32,          # ProteinMPNN samples per parent per round, split over the arms
        "parents": 3,            # best designs (any round) used as parents of the next round
        "parent_min_hamming": 3, # parents must differ by at least this many residues
        "interface_cutoff": 5.0, # A: binder residues this close to the target are redesigned
        "shell_cutoff": 8.0,     # A: second shell, enabled as an extra arm when progress stalls
        "temps": [0.1, 0.2, 0.3],
        "scopes": ["interface"], # 'interface' | 'shell'
        "soluble": True,         # SolubleMPNN weights
        "backbone_noise": 0.1,
        "use_given_structure_for_parent0": True,
        "arm_floor": 0.1,        # minimum share of the round each arm keeps
    },
    "select": {"predict_budget": 16, "min_changes": 1, "max_change_frac": 0.5, "min_hamming": 2},
    "constraints": {"forbid": "C", "max_ala_frac": 0.25, "max_run": 4, "min_his": 0, "max_his": None},
    "objective": {"weights": None, "agg": "min", "gates": None},   # None -> defaults for the predictor (see objective.py)
    "monitor": {"min_delta": 0.005, "patience": 2, "window": 3, "min_rounds": 2, "stop_on_plateau": False,
                "target_objective": None, "max_predictions": None},
    "predict": {"num_samples": 5, "chunk_size": 8, "seeds": [1]},
    "backend": {"type": "plain"},
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def build(user):
    cfg = _merge(DEFAULTS, user)
    # `name` becomes the run label, hence a remote directory that the backend creates, `rm -rf`s and
    # names inside ssh command strings. Anything else there would run on the cluster.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", str(cfg.get("name", ""))):
        raise ValueError("config name must match [A-Za-z0-9][A-Za-z0-9._-]* (it becomes a run label and a "
                         "remote directory): %r" % (cfg.get("name"),))
    b = cfg["binder"]
    if not b.get("sequence") or not b.get("structure"):
        raise ValueError("binder.sequence and binder.structure are required")
    if not cfg["targets"]:
        raise ValueError("at least one target is needed")
    names = [t["name"] for t in cfg["targets"]]
    if len(set(names)) != len(names):
        raise ValueError("target names must be unique")
    bad = [n for n in names if not re.fullmatch("[a-z0-9]+(_[a-z0-9]+)*", n)]
    if bad:
        raise ValueError("target names must be lower-case letters/digits (AF3 lower-cases job names and the scorer matches files by name): %s" % bad)
    for t in cfg["targets"]:
        if not t.get("entities"):
            raise ValueError("target %s needs entities" % t["name"])
    if cfg["predictor"] not in ("af3", "alphafast", "esmfold2"):
        raise ValueError("predictor must be af3, alphafast or esmfold2")
    if cfg["screen"].get("predictor") and cfg["screen"]["predictor"] == cfg["predictor"]:
        raise ValueError("screen predictor must differ from the final predictor")
    if not 0 < cfg["design"]["parents"]:
        raise ValueError("design.parents must be positive")
    for s in cfg["design"]["scopes"]:
        if s not in ("interface", "shell"):
            raise ValueError("unknown scope " + s)
    return cfg

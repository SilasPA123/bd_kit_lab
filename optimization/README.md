# optimization

Successive rounds of interface redesign on a binder you already selected: SolubleMPNN redesigns the residues that face the target, AF3 (or
AlphaFast / ESMFold2) re-predicts every candidate against every target, a monitor tracks whether the statistics are going up or down, and
the next round is spent where it has been paying off. It stops by budget, plateau or target score, and you can resume or extend at any time.

Standard library only. The engine knows nothing about SLURM or this repository: it talks to one small interface (`backends/base.py`).

## Quick start (this repository)

    python launch.py optimize init   --config optimization/examples/two_targets.example.json --dir runs/binder1
    python launch.py optimize step   --dir runs/binder1                 # DRY RUN: prints what it would submit, changes nothing
    python launch.py optimize run    --dir runs/binder1 --submit        # 5 rounds by default, polls the cluster, resumable
    python launch.py optimize status --dir runs/binder1
    python launch.py optimize extend --dir runs/binder1 --rounds 10     # more rounds, whenever you want
    python launch.py optimize run    --dir runs/binder1 --submit --max-minutes 240     # an intermittent sitting
    python launch.py optimize run    --dir runs/binder1 --submit --until-plateau       # sweep until it stops improving
    python launch.py optimize best   --dir runs/binder1 --n 5           # shortlist, sequences at least 3 residues apart

`python -m optimization ...` is the same command line. `--backend mock` runs the full loop on a simulated landscape (no cluster).
Nothing is submitted without `--submit`. A dry run never changes the saved state.

## What one round does

1. **Parents.** The best designs of ALL rounds so far (default 3, at least 3 residues apart). Round 0 re-predicts the binder you gave, with the
   same predictor, so every later number has a real baseline.
2. **Interface.** From the parent's complex model: binder residues with a heavy atom within `interface_cutoff` (5 A) of any target chain are
   redesigned; every other position is fixed (`fixed_positions_jsonl`, 1-based chain index, keyed by the PDB stem). The model for round 1 is
   the structure you gave; later rounds use the parent's own predicted model of its weakest target.
3. **ProteinMPNN (soluble weights)**, one job per parent and *arm*. An arm is a sampling setting (temperature x scope).
4. **Filters.** Sequences identical to the parent or already evaluated, any change at a fixed position, forbidden residues INTRODUCED by the
   redesign, alanine fraction, homopolymer runs, His count, too many changes. Limits are "no worse than the parent", so a Cys the parent
   already carries at a fixed position does not reject every child.
5. **Prediction** of the selected candidates against every target (chunked jobs), optionally after a cheap `screen` predictor.
6. **Scoring** (`score_models.py`, runs on a CPU node): ipSAE, pDockQ, ipTM, pTM, pLDDT, interface pLDDT per target.
7. **Objective**, **monitor**, **decision** (below), then the next round.

## Objective

Per target: weighted mean of normalised metrics (AF3 default: ipSAE .35, ipTM .25, pDockQ .20, interface pLDDT .10, pTM .10; ESMFold2 has no PAE,
so ipSAE is absent and the other weights are renormalised). Across targets: the minimum (weakest link, so a cross-reactive binder
is only as good as its worst species) or the mean (`objective.agg`). A **gate** (default ipSAE and pDockQ >= 0.5 for AF3) must hold on every
target; gate passers always rank above non-passers. A design with a missing target prediction has no objective and cannot win by omission.

## How it prioritises improvement

- **Parents come from the global ranking**, never only from the last round, so a bad round cannot lose the best design.
- **Arms are allocated by results.** A candidate "succeeds" when it beats its parent. The next round splits its sequences across arms in
  proportion to the Laplace-smoothed success rate (with a floor of 10% per arm, so no arm is starved).
- **Trend** (`status`): `improving` (best rose by `min_delta` within `patience` rounds), `plateau` (no rise for `patience` rounds),
  `declining` (top-k mean fell and its slope over `window` rounds is negative). On `plateau` or `declining` the second shell
  (`shell_cutoff`, 8 A) is added as an extra arm to widen the search.
- **Stopping**: round budget (`rounds`, default 5; `extend` raises it), `--until-plateau`, `monitor.target_objective`,
  `monitor.max_predictions`. The final pick is the best by (gate, objective) across everything evaluated.

## Files in the campaign directory

`state.json` (everything, written atomically after each transition; a lock file prevents two sittings at once), `designs.csv`,
`trend.csv`, `best.fasta`, `r<k>/` (per round: PDBs, fixed-position JSONs, prediction inputs), `models/`, `given/`.

## Configuration

Only `binder` and `targets` are required (see `examples/`). Defaults live in `config.py`; the ones you will touch most:

| key | default | meaning |
|---|---|---|
| `rounds` | 5 | budget for this sitting (`extend` adds more) |
| `predictor` / `screen.predictor`, `screen.keep` | af3 / none | final predictor; optional fast pre-screen (e.g. esmfold2) |
| `design.num_seqs`, `design.parents` | 32, 3 | ProteinMPNN samples per parent per round, parents per round |
| `design.interface_cutoff`, `design.hold` | 5.0 A, [] | what counts as interface; positions that must never change |
| `design.temps`, `design.scopes` | [0.1, 0.2, 0.3], ["interface"] | the arms |
| `select.predict_budget` | 16 | candidates predicted per round |
| `constraints` | no C, Ala <= 25%, run <= 4 | sequence filters (relative to the parent) |
| `objective.weights`, `objective.agg`, `objective.gates` | per predictor, min, per predictor | what "better" means |
| `monitor.patience`, `min_delta`, `stop_on_plateau`, `target_objective`, `max_predictions` | 2, 0.005, false, none, none | when to stop |

A target is `{"name": "human", "entities": [{"ids": ["A","B","C"], "sequence": "..."}]}`; names must be lower-case. For AF3 an entity keeps its
id list; `msa_data_json` (a cached AF3 data-pipeline output on the cluster) is embedded into the inputs so the target MSA is not recomputed
(plain backend, uses `scripts/af3_msa_cache.py`).

## Using it in another pipeline

Copy the folder `optimization/` (drop `backends/plain.py` and `examples/` if you like). Subclass `backends/base.Backend`: seven methods
(`submit_design`, `submit_predict`, `submit_score`, `poll`, `fetch_design`, `fetch_scores`, `fetch_model`), documented in that file; tickets are
plain dicts, so the campaign survives restarts. `backends/mock.py` is a complete worked example, and `tests/` shows how to drive the engine:

    python -m unittest optimization.tests.test_optimization -v

## Status and limits (read before trusting numbers)

- The engine, monitor, filters, resume/extend, retry, screen stage and dry runs are covered by unit tests on the simulated backend.
- The plain backend has been checked by DRY RUN only (rendered `launch.py` commands, input layout, file names, MPNN fixed-position format
  verified against the ProteinMPNN source). **It has not yet run a live round on the cluster.** The first live use should be one round on one binder.
- ESMFold2 returns no PAE, so there is no ipSAE under it, and its interface metrics are rougher; use it as a `screen`, and judge finalists with AF3.
- The objective is a heuristic combination of model confidences, not binding. AF3 is not an experiment.

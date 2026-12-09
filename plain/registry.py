"""Catalogue of every tool available on the Duke cluster.

`wired=True` means an adapter in adapters.py renders the sbatch commands.
`wired=False` means the tool is installed/known but has no adapter yet; it is kept here so
`doctor` can check its path and `recommend` can mention it.

Categories: backbone, sequence, structure, score, analysis.
"""

REGISTRY = {
    # ---------------------------------------------------------------- backbone
    "rfd1": dict(
        category="backbone", wired=True, gpu=True,
        summary="RFdiffusion v1 (hydra CLI). Binder / motif scaffolding from a PDB + contigs.",
        best_for=["binder", "motif_scaffold", "symmetric_oligomer"],
        params=dict(pdb="input PDB (required)", contigs="RFdiffusion contig string (required)",
                    hotspots="e.g. [A30,A33]", num_designs="int, default 10",
                    extra="extra hydra overrides, e.g. 'diffuser.T=25'"),
        outputs="RFD_<n>.pdb (+ .trb)",
    ),
    "rfd3": dict(
        category="backbone", wired=True, gpu=True,
        summary="RFdiffusion3 (foundry). Atom-level hotspots, fixed-atom control, more sampler knobs.",
        best_for=["binder", "motif_scaffold", "small_molecule_binder"],
        params=dict(spec="RFD3 JSON spec path, native RFD3 syntax (required)",
                    pdb="structure the spec points at; every spec entry is repointed at the uploaded copy",
                    n_batches="int, default 10", step_scale="default 3.0", gamma_0="default 0.2",
                    extra="extra hydra overrides"),
        outputs="out_dir/*.cif.gz",
        notes="Hotspot conditioning needs the pipelines.py patch (max_ppi_hotspots_frac_to_provide=1.0); "
              "the adapter applies it idempotently.",
    ),
    "rfd4": dict(
        category="backbone", wired=True, gpu=True,
        summary="RFD4-Proteina (Baker/NVIDIA preprint, flow matching, sequence-structure co-design). "
                "Binders, motifs, enzymes, small molecules, nanobodies; partial diffusion; inverse folding.",
        best_for=["binder", "motif_scaffold", "small_molecule_binder", "redesign"],
        params=dict(target="target PDB/CIF; the binder spec is written in the job (alternative to inputs)",
                    chain="target chain, default A", residues="target range e.g. 17-131 (default whole chain)",
                    target_contig="raw target tokens e.g. 'A17-60,A70-131'",
                    split_breaks="true: each continuous run of the target becomes its own chain (targets with missing loops)", hotspots="e.g. A56,A115",
                    binder_len="default 50-120", inputs="ready spec YAML/JSON, annotated CIF or dir (alternative to target)",
                    mode="generate (default) | partial | inverse_folding",
                    num_replicates="designs per input, default 8", batch_size="default 8; test longest input at 1",
                    recycle="recycle_strategy, default medium/front_loaded (ppi) or medium/flat (inverse_folding)",
                    fraction="partial: fraction of steps re-run, default 0.3",
                    t_backbone="partial: advanced, with t_latent", nsteps="sampling steps, default 60",
                    tsr_k="inverse_folding: sequence temperature, default 4", tsr_k_bb="backbone temperature",
                    metrics="comma tags e.g. ppi_refolding,hotspot_conditioning (needs oracle); default none",
                    config="experiment YAML run with --config-path/--config-name",
                    compile="true keeps the torch.compile warm-up",
                    spec="spec YAML inside `inputs` when inputs is a directory, e.g. vhh.yaml",
                    hotspot_atoms="atom-level hotspots instead of residue-level",
                    min_seg="with split_breaks, shortest run kept as a chain, default 10",
                    name="name written into the generated spec, default binder",
                    no_seq="true writes a backbone-only spec",
                    task="task family that picks the default recycle strategy, default ppi",
                    t_latent="partial: explicit latent time, with t_backbone",
                    seed="int; left empty the tool picks one",
                    save_chain_of_interest="true also writes the binder chain on its own",
                    extra="extra hydra overrides"),
        outputs="out_dir/rfd4/inference_samples/*_generated.cif",
        notes="Preprint, not peer reviewed (Corley, Didi, Kazman, Brent et al. 2026). Hydra key=value, not --flags. "
              "Install: maintenance/create_rfd4_env.sbatch. Pinned commit 274c366 and HF revision a06e250. "
              "Refolding metrics need an AF3/OpenFold3 apptainer oracle (not installed). "
              "For nanobodies use a config (examples/antibody_design/vhh).",
    ),
    "rfd4_search": dict(
        category="backbone", wired=True, gpu=True,
        summary="RFD4-Proteina reward-guided beam search (branch and select on structure or oracle rewards).",
        best_for=["binder", "small_molecule_binder"],
        params=dict(preset="inference_experiment name (inference_beam_example needs AF3; sm_binder_hbond_search is structure-only)",
                    config="or a full experiment YAML with a search block", target="as rfd4", inputs="as rfd4",
                    num_replicates="as rfd4", spec="as rfd4", chain="as rfd4", residues="as rfd4",
                    target_contig="as rfd4", split_breaks="as rfd4", min_seg="as rfd4", hotspots="as rfd4",
                    hotspot_atoms="as rfd4", binder_len="as rfd4", name="as rfd4", no_seq="as rfd4",
                    batch_size="as rfd4", recycle="as rfd4", task="as rfd4", nsteps="as rfd4",
                    tsr_k_bb="as rfd4", metrics="as rfd4", seed="as rfd4",
                    save_chain_of_interest="as rfd4", compile="as rfd4",
                    extra="extra hydra overrides"),
        outputs="out_dir/rfd4/inference_samples/*, metrics CSV",
        notes="Structure-only rewards (interchain_interactions) need no oracle. See docs/how-to/search.md in the repo.",
    ),
    "rfd4_evaluate": dict(
        category="scoring", wired=True, gpu=True,
        summary="RFD4-Proteina offline metrics on a folder of structures (rfd4-evaluate).",
        best_for=["binder"],
        params=dict(inputs="folder of structures (required)", metrics="comma metrics_tags (required)",
                    extra="extra hydra overrides"),
        outputs="out_dir/eval/",
        notes="Refolding tags need the oracle. Structure-only tags (e.g. interchain_interactions) do not.",
    ),
    "bindcraft": dict(
        category="backbone", wired=True, gpu=True,
        summary="BindCraft v1: AF2-multimer hallucination + built-in MPNN + filters. Backbone AND sequence.",
        best_for=["binder"],
        params=dict(settings="target settings JSON (required)", advanced="advanced settings JSON (required)",
                    filters="filters JSON; left out BindCraft uses its own default set",
                    pdb="target structure; uploaded, and the settings file's starting_pdb is "
                        "repointed at the uploaded copy inside the job",
                    script="bindcraft.py (default, single target) | bindcraft_dual.py (dual-target driver)"),
        outputs="<design_path>/Accepted, Trajectory, stats CSVs",
        notes="Runs in the shared conda env /opt/apps/rhel9/miniconda3-4/envs/BindCraft.",
    ),
    "bindcraft2": dict(
        category="backbone", wired=True, gpu=True,
        summary="BindCraft 2 (own uv venv, own AF2 weights). Currently on hold for dual-target work.",
        best_for=["binder"],
        params=dict(config="campaign JSON (required unless args= is given)",
                    pdb="target structure; uploaded, and written into the config's single "
                        "targets[].target_path inside the job. Refused when the config names more "
                        "than one target",
                    args="full CLI argument string instead of a campaign JSON",
                    extra="key=value overrides"),
        outputs="see campaign JSON",
        notes="Needs BINDCRAFT_AF2_PARAMS exported (adapter does it).",
    ),
    "mosaic": dict(
        category="backbone", wired=True, gpu=True,
        summary="Mosaic: JAX gradient design with composable losses over Boltz-1/2, ESMFold2, AF2, Protenix.",
        best_for=["binder", "conformational_switch"],
        params=dict(script="Python script to run inside mosaic's venv (required)",
                    data="local folder uploaded whole and exported as $DATA for the script",
                    args="arguments passed to the script"),
        outputs="whatever the script writes to $OUT",
        notes="Mosaic is a LIBRARY, not a CLI: you write the loss/optimizer script. Its own venv "
              "(mosaic/.venv, python 3.12) has boltz, boltzgen, jax. Examples live in mosaic/examples/. "
              "$OUT and $PLAIN_REPO are exported for the script. First JAX call is slow (JIT).",
    ),
    "boltzgen": dict(
        category="backbone", wired=True, gpu=True,
        summary="BoltzGen binder-design CLI (ships in mosaic's venv).",
        best_for=["binder"],
        params=dict(args="full boltzgen argument string (free-form passthrough, used when `spec` is not given)",
                    dir="local folder uploaded whole (target CIF + scaffold YAMLs the spec references by relative path)",
                    spec="design YAML inside `dir` (structured form)", mode="run (default) | check",
                    protocol="default nanobody-anything", num_designs="default 100", budget="default 20",
                    cache="model cache dir", extra="extra CLI flags"),
        outputs="structured form: out/bg (run) or out/check (annotated CIF, B-factor 80 = binding residue)",
        notes="Free-form `args` passthrough is unvalidated. The structured form (added 2026-11-02 for the pMHC nanobody arms) "
              "renders `boltzgen run|check <dir>/<spec> --output ... --protocol ...`; dry-run verified only. "
              "Run mode=check first (CPU-cheap). `binding:` numbers are label_seq_id, 1-indexed per chain.",
    ),
    "rfdesign": dict(
        category="backbone", wired=True, gpu=True,
        summary="RFdesign (Wang et al., Science 2022): hallucination and inpainting with RoseTTAFold, for motif scaffolding. "
                "Older than RFD3/RFD4; useful for motif scaffolds and loop/segment filling.",
        best_for=["motif_scaffold"],
        params=dict(mode="hallucinate (default) | inpaint", pdb="template PDB (required)",
                    mask="hallucinate: gap/contig spec, e.g. 15,A119-140,15,A63-82,5",
                    contigs="hallucinate: contigs with len=, or inpaint: e.g. A25-50,10,A61-79",
                    len="hallucinate with contigs: length range, e.g. 80-100",
                    num="designs (hallucinate --num, inpaint --num_designs), default 1",
                    steps="hallucinate optimisation, default g600 (g=gradient, m=MCMC, comma-separated)",
                    receptor="hallucinate: target PDB to model the protein in context of",
                    exclude_aa="hallucinate: residues never chosen, e.g. C", force_aa="hallucinate: fixed residues, e.g. A112K",
                    extra="any other flag from the repo READMEs"),
        outputs="rfd/design_<n>.npz, .pdb (hallucinate) or .pdb/.trb (inpaint), plus .fas for MCMC runs",
        notes="Runs from a copy of the lab repo with both weight files downloaded (BFF_last.pt, BFF_mix_epoch25.pt, over "
              "https), at <your space>/rfdesign/RFDesign, env <your space>/rfdesign/SE3-nvidia (python 3.9, torch "
              "1.9+cu111, dgl 0.8.2) "
              "built by maintenance/create_rfdesign_env.sbatch. torch 1.9 + cu111 has no sm_89 kernels: a5000/a6000 only, "
              "NOT 5000_ada. Produces backbones and sequences from a 2021-era model: re-predict with AF3/ESMFold2 before "
              "trusting any design. Smoke status: see docs/TOOL_IMPLEMENTATION.md.",
    ),
    "colabdesign": dict(
        category="backbone", wired=True, gpu=True,
        summary="ColabDesign (AF2 hallucination / fixbb / binder), via the shared BindCraft conda env.",
        best_for=["binder", "motif_scaffold"],
        params=dict(script="Python script to run (required)", args="arguments passed to the script",
                    source_tree="true puts the shared ColabDesign checkout on PYTHONPATH; it calls np.int "
                                "and breaks on import, so leave it false unless you need that checkout"),
        outputs="whatever the script writes to $OUT",
        notes="Library, not a CLI: you write the script. Confirmed importable in the BindCraft conda env "
              "(colabdesign 0.6.0 + jax). That env is shared and read-only to me, so never pip-install into it.",
    ),
    "optimize_mpnn": dict(
        category="optimize", wired=True, driver=True, gpu=True,
        needs=["mpnn"], needs_any=["af3", "alphafast", "esmfold2"],
        summary="Interface redesign loop for a binder that already works: SolubleMPNN on the interface residues, "
                "re-prediction against every target, weakest-link score and a monitor that steers the next round "
                "(the optimization/ module). A DRIVER: it runs on your machine and submits the mpnn and predictor jobs.",
        best_for=["binder", "redesign", "improve_hit"],
        params=dict(config="JSON config (binder, targets, predictor, ...); see optimization/examples/ (required for init)",
                    dir="campaign directory, e.g. runs/<binder> (state.json lives here)",
                    command="not a -p param: use `python launch.py optimize init|step|run|status|extend|retry|best|report`"),
        outputs="<dir>/state.json, designs.csv, trend.csv, best.fasta, r<k>/",
        notes="Not run through `launch.py run`: use `python launch.py optimize ...` (see optimization/README.md). step/run are "
              "DRY unless --submit. The simulated backend and the unit tests pass, and the plain backend was exercised by "
              "dry run only: the first live use should be ONE round on ONE binder (a multi-target binder needs every "
              "target listed). Health is derived from mpnn plus at least one of af3/alphafast/esmfold2.",
    ),
    "raygun": dict(
        category="optimize", wired=True, gpu=True,
        summary="Raygun (Nature 2026): sequence-only variants of ONE template binder with chosen length, indels and "
                "substitutions (ESM-2 650M latent), ranked by pseudo-log-likelihood. Not target-aware.",
        best_for=["binder", "redesign", "miniaturization"],
        params=dict(fasta="template FASTA, first record only (required); give one binder",
                    minlength="minimum variant length (required)", maxlength="maximum variant length (required)",
                    noise="noise ratio, default 0.1; README recommends 0 to 0.5, the CLI's own default of 1.0 is too diverse",
                    num_samples="sequences kept after PLL filtering, default 50",
                    sample_ratio="raw samples per kept sample, default 10",
                    model="2.2M | 4.4M | 8.8M, default 8.8M (recommended)", numcycles="default 1",
                    randomize_noise="true draws each sample's noise in [0, noise]",
                    penalizerepeats="true penalises repeats in the PLL", extra="extra raygun-sample-single flags"),
        outputs="raygun/filtered_<noise>_<n>.fasta (kept), raygun/*.fasta (raw), raygun/*.pll.tsv",
        notes="Output goes to make-inputs, then AF3/AlphaFast/ESMFold2 against the target: Raygun never sees it, so a "
              "high PLL says 'plausible protein', not 'binds'. Own env at <your space>/raygun (fair-esm 2.0.0 "
              "conflicts with "
              "esmfold2_venv), pinned to commit a74d797; weights live in raygun/torch_home. CC-BY-NC(-SA) 4.0: academic "
              "use is fine, cite Devkota et al. Nature 2026 (doi 10.1038/s41586-026-10842-8). Install job "
              "maintenance/create_raygun_env.sbatch; dry-run verified only until that job and a smoke run pass.",
    ),
    "evopro": dict(
        category="optimize", wired=True, gpu=True,
        summary="EvoPro (Kuhlman Lab): genetic algorithm alternating AF2-multimer prediction and "
                "ProteinMPNN/LigandMPNN diversification, with a configurable multi-term score (multistate capable).",
        best_for=["binder", "redesign"],
        params=dict(workdir="local dir with evopro.yaml, af2.flags, mpnn_evopro.yaml, json.flags and the "
                            "sequence file or PDB (required); uploaded as a whole",
                    skip_json="true if residue_specs.json is already in workdir (skips generate_json.py)",
                    config="config file name inside workdir, default evopro.yaml",
                    extra="extra args for run_evopro.py"),
        outputs="run/outputs/scores.csv and run/outputs/ (compressed data, plots, optional pdbs_per_iter)",
        notes="MIT; PNAS 2023 (doi 10.1073/pnas.2307371120, experimental: 4 of 23 designs KD<150 nM) and Current "
              "Protocols 2025 (doi 10.1002/cpz1.70208, multistate). One maintainer. Open issue #35: AF2 refolds "
              "reassign chain names, which can misalign interface scores; the fix PR is not merged. Example configs "
              "carry the authors' /proj/kuhl_lab paths; the adapter rewrites them to the install. "
              "Install: maintenance/create_evopro_env.sbatch (not run yet). The AF3 variant is not wired.",
    ),
    # ---------------------------------------------------------------- sequence
    "mpnn": dict(
        category="sequence", wired=True, gpu=False,
        summary="ProteinMPNN (vanilla or soluble weights). Sequences for fixed backbones.",
        best_for=["binder", "redesign", "motif_scaffold"],
        params=dict(pdb="PDB or directory of PDBs (required)", chains="chains to design, e.g. 'B' (required)",
                    num_seqs="per backbone, default 8", temp="sampling temp, default 0.2",
                    backbone_noise="default 0.1", seed="default 37", soluble="true/false, default false",
                    fixed_positions_jsonl="optional", bias_aa_jsonl="optional",
                    tied_positions_jsonl="optional; positions tied across chains, for homo-oligomers",
                    bias_by_res_jsonl="optional; per-position, per-amino-acid bias (L x 21 per chain)",
                    extra="extra CLI flags"),
        outputs="seqs/<name>.fa with global_score in headers",
    ),
    # --------------------------------------------------------------- structure
    "af3": dict(
        category="structure", wired=True, gpu=True,
        summary="AlphaFold 3 (container, jackhmmer MSA or embedded MSA).",
        best_for=["complex_validation", "monomer"],
        params=dict(inputs="dir of AF3 JSONs or one JSON (required)", num_samples="default 5",
                    no_msa="true = JSONs already carry MSA fields (--norun_data_pipeline)",
                    target_pdb="dual-target chains only: fold every design against the target chain of "
                               "THIS structure (absolute cluster path) instead of the backbone the "
                               "sequences were designed on. Read by the chain, not by this tool",
                    target_chain="which chain of target_pdb is the target, default A"),
        outputs="<name>/<name>_model.cif + summary_confidences.json",
    ),
    "alphafast": dict(
        category="structure", wired=True, gpu=True,
        summary="AlphaFast: AF3 weights, MMseqs2 MSA, ~2.5x faster.",
        best_for=["complex_validation", "monomer", "screening"],
        params=dict(inputs="dir of AF3 JSONs (required)", num_samples="default 5",
                    no_msa="true = JSONs already carry MSA fields, skip MMseqs2 phase",
                    target_pdb="dual-target chains only: fold every design against the target chain of "
                               "THIS structure (absolute cluster path) instead of the backbone the "
                               "sequences were designed on. Read by the chain, not by this tool",
                    target_chain="which chain of target_pdb is the target, default A"),
        outputs="<name>/<name>_model.cif + summary_confidences.json",
    ),
    "esmfold2": dict(
        category="structure", wired=True, gpu=True,
        summary="ESMFold2 (Biohub fork). MSA-free, fast screen. Single-chain ipTM comes back None.",
        best_for=["screening", "monomer", "complex_validation"],
        params=dict(inputs="dir of AF3-format JSONs (required)", num_loops="default 3",
                    num_sampling_steps="default 50", num_diffusion_samples="default 1", seed="default 0",
                    designed_chains="chains treated as designed, default A",
                    revision="IGNORED by the current script: the shared esmfold2_module lock file owns the pin",
                    esmc_path="IGNORED by the current script, same reason as revision; kept for old callers",
                    allow_download="true lets the job reach Hugging Face and rewrite refs/main in the shared cache",
                    target_pdb="dual-target chains only: fold every design against the target chain of "
                               "THIS structure (absolute cluster path) instead of the backbone the "
                               "sequences were designed on. Read by the chain, not by this tool",
                    target_chain="which chain of target_pdb is the target, default A"),
        outputs="CIFs with injected metrics",
        notes="Needs the Biohub forks of esm/transformers in its own venv; never swap in fair-esm.",
    ),
    "boltz": dict(
        category="structure", wired=True, gpu=True,
        summary="Boltz-1/2 predict CLI (mosaic venv). Structure + affinity; takes YAML/FASTA, not AF3 JSON.",
        best_for=["complex_validation", "affinity", "small_molecule_binder"],
        params=dict(data="input YAML/FASTA file or directory (required)",
                    checkpoint="optional .ckpt (e.g. boltz_weights/boltz2_conf.ckpt); default is Boltz-1",
                    diffusion_samples="default 1", recycling_steps="default 3", sampling_steps="default 200",
                    step_scale="lower = more diverse; 1.638 Boltz-1, 1.5 Boltz-2",
                    output_format="pdb|mmcif, default mmcif", seed="int",
                    accelerator="gpu (default) | cpu", extra="extra boltz flags"),
        outputs="out_dir/predictions/<name>/",
        notes="Its own input format, NOT the AF3 JSON used by af3/alphafast/esmfold2, so make-inputs does "
              "not feed it. Weights cache is ~/.boltz; boltz_weights/ holds boltz2_conf.ckpt + boltz2_aff.ckpt. "
              "The adapter never passes --use_msa_server: that flag uploads your sequences to an external "
              "public server. Add it via `extra` yourself if you intend that.",
    ),
    "novelty": dict(
        category="score", wired=True, gpu=True,
        summary="Approximate Adaptyv novelty level 1-4 for single-chain sequences (lbquinto/adaptyv-novelty-scoring-approx): "
                "MMseqs2 vs SwissProt+PDB, ESMFold v1 fold, Foldseek vs PDB+AFDB-SwissProt.",
        best_for=["challenge_submission", "screening"],
        params=dict(csv="CSV with columns name,sequence (or use fasta=)", fasta="FASTA of designs; converted to the CSV on the node",
                    threads="default 8", cov_min="structural hit coverage, default 0.7", skip_fold="true = reuse PDBs in the workdir"),
        outputs="scores.csv (level, level_strict, seq_ident_x_qcov, struct_best_qtm, mean_plddt, best hits) + scores.meta.json",
        notes="NOT the competition's checker and NOT validated by us. Upstream (1 day old at wiring time, pseudonymous author) "
              "compared ~110 level-3/4 miniproteins for ONE target against Adaptyv: ~82% agreed on 3, ~15% were really 4, ~3% were 2; "
              "levels 1 and 2 and other targets untested. Antibodies unsupported. Treat as a screen. Single chain only: "
              "score the BINDER sequence, never a complex. Own venv (transformers 5.18, torch 2.9.1), never install into a shared one. "
              "Needs foldseek and mmseqs on PATH plus ~4 reference DBs; installed 2026-10-09 by maintenance/create_novelty_env.sbatch (job 59276222), DBs re-fetched 2026-10-22; about 30 jobs have run since.",
    ),
    "protonpotts": dict(
        category="score", wired=True, gpu=True,
        summary="Proton-PottsMPNN (Jacobsen et al., bioRxiv 2026): Potts energy with explicit His/Asp/Glu "
                "protonation tokens. Used here to SCORE existing complexes under counterfactual protonation "
                "states; the tool's pH-switch DESIGN engine is not wired.",
        best_for=["ph_selectivity", "complex_validation"],
        params=dict(indir="dir of complex CIF/PDB files (required)", binder_chain="default B",
                    glob="default *.cif", limit="int, first N only (smoke tests)",
                    controls="comma list PATH:CHAIN of control structures"),
        outputs="protonpotts_designs.csv, protonpotts_sites.csv, protonpotts_summary.json",
        notes="PREPRINT, not peer reviewed; its README cites the PottsMPNN PNAS DOI as if it were this paper. "
              "g_bind is a model-unit proxy, only comparable against controls. Needs HBPLUS, another group's "
              "build, run in place: its path is not shipped, ask the lab. Labeller AUPR is ~0.70 for His and ~0.33 for acids per the authors.",
    ),
    "protonpotts_design": dict(
        category="sequence", wired=True, gpu=True,
        summary="Proton-PottsMPNN pH-switch redesign of EXISTING backbones: pins protonated His/Asp/Glu centres "
                "and redesigns their neighbourhood (block descent, lambda sweep stability to selectivity).",
        best_for=["ph_selectivity", "redesign"],
        params=dict(indir="dir of complex CIFs (required)", names="comma list of stems, default all",
                    binder_chain="default B", lambdas="default 0.3,0.5,0.7,0.9",
                    centers="default HIS-P,HIS-P", seed="int"),
        outputs="designs.tsv, designs.fasta, errors.txt",
        notes="Unvalidated designs: fold with AF3 (cached target MSA) before use. Same preprint caveats as protonpotts.",
    ),
    "colabfold": dict(
        category="structure", wired=True, gpu=True,
        summary="LocalColabFold 1.5.5 (AF2, Duke OIT install). Single-sequence by default, never the public MSA server unless asked.",
        best_for=["monomer", "complex_validation"],
        params=dict(inputs="FASTA, CSV or a directory of them (required); chains of a complex joined with ':'",
                    msa_mode="default single_sequence; any mmseqs2_* mode needs allow_msa_server=true",
                    allow_msa_server="true uploads sequences to api.colabfold.com (default false)",
                    model_type="default auto (multimer when the input has ':')", num_models="default 5",
                    num_recycle="default 3", num_seeds="default 1", extra="extra colabfold_batch flags"),
        outputs="cf/<name>_*_rank_*.pdb and *_scores_rank_*.json",
        notes="Uses the OIT install under /opt/apps (the module ColabFold/1.5.5). AF2 weights are symlinked from BindCraft's "
              "params into a per-run data dir. DRY RUN VERIFIED ONLY: the download-marker file names and the --data layout "
              "are from memory of colabfold's download.py, so the first run decides (use an empty out dir and read the log). "
              "AlphaFast is still the faster route for AF3-quality complexes.",
    ),
    "rfaa": dict(
        category="structure", wired=True, gpu=True,
        summary="RoseTTAFold All-Atom (Baek et al., Science 2024): structure prediction for protein complexes with "
                "ligands, nucleic acids and covalent modifications. Slower than AF3/AlphaFast, useful as a second opinion.",
        best_for=["small_molecule_binder", "complex_validation"],
        params=dict(fasta="one protein chain (becomes chain A); give this OR config",
                    config="your hydra yaml (defaults: [base]); fasta/ligand paths inside it must be absolute cluster paths",
                    job_name="default rfaa", max_cycle="recycles, default 4 (the paper uses 10 for hard cases)",
                    num_cpus="MSA cpus, default 4", mem_gb="MSA memory, default 32",
                    signalp="skip (default, a no-op stand-in) | real (needs the env's registered signalp6)",
                    extra="extra hydra overrides, e.g. loader_params.MAXCYCLE=10"),
        outputs="rfaa/<job_name>.pdb and <job_name>_aux.pt (confidence), plus the MSA/template files in the run dir",
        notes="Env at <your space>/rfaa/env (built by maintenance/create_rfaa_env.sbatch, verified on an a6000: torch "
              "2.0.1+cu118, "
              "dgl 1.1.2, se3_transformer). Code, weights (RFAA_paper_weights.pt) and sequence DBs (UniRef30, bfd, pdb100) "
              "are the WieheLab/programs copy used in place, read-only (the older WieheLab/MMH copy has dangling DB links). MSA generation (make_msa.sh: hhblits + psipred + hhsearch) "
              "dominates the runtime. signalp6 is NOT registered (DTU licence): a no-op stand-in skips signal-peptide "
              "trimming, which does not matter for designed binders. Smoke status: see docs/TOOL_IMPLEMENTATION.md.",
    ),
    # ------------------------------------------------------------ score/analysis
    "abstab": dict(
        category="score", wired=False, gpu=True, blocked=(
            "Its README requires a dedicated conda env (python 3.12 + a torch wheel matching the driver's "
            "CUDA) and LoRA weights pulled from HuggingFace (Yehlin/absolute-stability). Neither the env "
            "nor the weights are on the cluster. It IS pip-installed in the main pipeline venv, but no "
            "stage ever called it, so there is no validated invocation to copy. Needs a compute-node "
            "install job first."),
        summary="absolute-stability-predictor: ESM3dG / SaProtdG per-residue dG and ddG from PDB/CIF.",
        best_for=["stability"], params={}, outputs="n/a",
    ),
    "foldx": dict(
        category="score", wired=False, gpu=False, blocked=(
            "Only the .zip exists (owned by another user, never unpacked). FoldX also needs an academic "
            "licence file next to the binary. Unpacking into your own space plus the licence is a setup "
            "step I will not do unattended."),
        summary="FoldX 5.1 (zip only). Stability / interface energy.",
        best_for=["stability", "interface_energy"], params={}, outputs="n/a",
    ),
    "pyrosetta": dict(
        category="score", wired=True, gpu=False,
        summary="PyRosetta 2024.39 (python 3.12) as a library: you write the script. Interface energy, relax.",
        best_for=["interface_energy", "relax"],
        params=dict(script="Python script to run with PyRosetta (required)", args="arguments passed to the script"),
        outputs="whatever the script writes to $OUT",
        notes="Runs from another dhvi member's conda env (group-readable), not an install of ours: its path is not "
              "shipped with the kit, so ask the lab for it. If that env moves, "
              "health reports the tool as blocked or missing. Licensed product: the lab's licence applies. Import and "
              "pyrosetta.init() NOT YET SMOKE-TESTED on a node. For energies without Python, the OIT modules Rosetta/3.9 "
              "and Rosetta/3.15 provide the C++ binaries.",
    ),
    "mmseqs2": dict(
        category="analysis", wired=True, gpu=False, needs_local_bin="mmseqs",
        summary="MMseqs2 (search, cluster, easy-cluster). CPU only.",
        best_for=["clustering", "msa"],
        params=dict(args="full mmseqs argument string, e.g. 'easy-cluster $IN $OUT/clu tmp --min-seq-id 0.9'",
                    infile="input file, uploaded and exported as $IN"),
        outputs="whatever the subcommand writes (run it with $OUT in the paths)",
        notes="The shared build at MMseqs2/build/bin/mmseqs has no execute bit and belongs to another "
              "user, so `setup-bin` copies it into your own plain_bin/ and chmods it there.",
    ),
    "cdhit": dict(
        category="analysis", wired=True, gpu=False, needs_local_bin="cd-hit",
        summary="CD-HIT sequence clustering by identity. CPU only.",
        best_for=["clustering"],
        params=dict(args="full cd-hit argument string, e.g. '-i $IN -o $OUT/clust -c 0.9'",
                    infile="input file, uploaded and exported as $IN"),
        outputs="as given in -o",
        notes="Same permissions story as mmseqs2; `setup-bin` copies cd-hit and cd-hit-est.",
    ),
    "seqkit": dict(
        category="analysis", wired=True, gpu=False, needs_local_bin="seqkit",
        summary="seqkit FASTA/FASTQ toolkit (stats, seq, grep, rmdup, split). CPU only.",
        best_for=["fasta_utils"],
        params=dict(args="full seqkit argument string, e.g. 'stats $IN'",
                    infile="input file, uploaded and exported as $IN"),
        outputs="stdout by default (captured in the slurm log) unless you redirect into $OUT",
        notes="Same permissions story as mmseqs2. This is a 2020 static build; check `seqkit version`.",
    ),

    # ------------------------------------------------------------------ filter
    # The half of a pipeline that is NOT a tool. Every one of these is a CPU job running a stdlib
    # script out of this repo's own scripts/, which means two things worth knowing before using them:
    # `launch.py push` has to have run, and their logic is ours to read rather than a black box.
    # They were ported from pipeline_opt_v2's own stages, named per entry, because the thresholds
    # matter more than the code and those thresholds came from runs, not from defaults.
    "filter_backbones": dict(
        category="filter", wired=True, gpu=False, uses_script="filter_backbones.py",
        summary="Drop the backbones that do not touch the hotspots: CA to CA within a cutoff, any one "
                "hotspot is a pass. The cheapest filter in a funnel, because what it removes would "
                "otherwise cost one sequence design plus one prediction per sequence.",
        best_for=["binder", "funnel"],
        params=dict(in_dir="directory of backbones, PDB or CIF (filled by the chain)",
                    hotspots="target residues, e.g. A384,A408 (empty = report only, reject nothing)",
                    target_span="the target range the generator was pointed at, e.g. 403-546, which "
                                "maps the hotspots onto a renumbered output (filled from the brief)",
                    anchors="binder residues that must themselves be at the interface",
                    cutoff="contact distance in A, default 6.0",
                    min_hotspots="how many must be contacted, default 1",
                    target_chain="default A", binder_chain="default B",
                    fail_if_empty="true to exit non-zero when nothing passes (the chain sets it when a later stage depends on this one)",
                    max_keep="keep at most this many, closest first (0 = all that pass)"),
        outputs="keep/ (the survivors), report.tsv (every input with its distances), summary.json",
        notes="Ported from pipeline_opt_v2 scripts/check_hotspot_contacts_opt.py: CA to CA, 6.0 A, ANY "
              "hotspot passes (requiring all of them is too strict for de novo binders), and a hotspot "
              "residue absent from the file is reported, not counted as a failure. Exits non-zero when "
              "nothing survives, so the chain stops instead of designing sequences for nothing. It "
              "measures on the GENERATOR'S output, whose target chain RFD3 renumbers from 1, so "
              "`target_span` is what keeps the hotspots meaning the residues the brief named.",
    ),
    "filter_seqs": dict(
        category="filter", wired=True, gpu=False, uses_script="filter_seqs.py",
        summary="Pick which ProteinMPNN sequences are worth folding: the best per backbone by "
                "global_score, and a composition limit on any single residue type.",
        best_for=["binder", "funnel"],
        params=dict(in_dir="ProteinMPNN seqs directory (filled by the chain)",
                    best_per_backbone="keep this many best-global_score designs per backbone, "
                                      "default 1 (0 = all)",
                    max_aa_pct="reject a design with more than this percent of one residue, "
                               "default 40 (0 = off)",
                    aa="which residue that limit is about, default A",
                    min_len="shortest design to keep (0 = no limit)",
                    max_len="longest design to keep (0 = no limit)",
                    fail_if_empty="true to exit non-zero when nothing passes (the chain sets it when a later stage depends on this one)",
                    max_total="overall cap, best global_score first (0 = no cap)"),
        outputs="seqs/ (ProteinMPNN's own layout, so the next stage needs no new code path), "
                "report.tsv, summary.json",
        notes="Two opt_v2 stages in one: select_best_seq_opt.py (its stage 2.6) and the low-alanine "
              "filter. The alanine problem there was 47 to 51 percent Ala caused by the fixed-position "
              "heuristic, and bias_aa moved it by under one point, which is why this is a filter and "
              "not a generator setting. Record 0 of each FASTA is rewritten because every input "
              "builder in this lab drops it.",
    ),
    "filter_structures": dict(
        category="filter", wired=True, gpu=False, uses_script="filter_structures.py",
        summary="Gate predicted complexes on ipTM, mean binder pLDDT, the predictor's ranking score and "
                "clashes. This is what makes a two-predictor funnel worth running: screen cheap, keep "
                "the survivors, spend AF3 only on them.",
        best_for=["binder", "funnel", "validation"],
        params=dict(in_dir="the predictor's out directory (filled by the chain)",
                    inputs_dir="the predictor's input JSONs, so the survivors' inputs can be re-emitted "
                               "for a second predictor (filled by the chain)",
                    designed_chains="chain(s) the mean pLDDT is taken over, default B",
                    min_iptm="0 = off", min_plddt="0 = off", min_ptm="0 = off", min_ranking="0 = off",
                    no_clash="true to drop anything the predictor flagged as clashing",
                    top_n="keep at most this many (0 = all passing)",
                    fail_if_empty="true to exit non-zero when nothing passes (the chain sets it when a later stage depends on this one)",
                    rank_by="iptm|plddt|ptm|ranking_score"),
        outputs="keep/ (survivors with their confidence sidecars), keep_inputs/ (their input JSONs), "
                "report.tsv, summary.json",
        notes="opt_v2's stage 4.6, reduced to what this kit can compute: ipSAE, pDockQ and the "
              "Ramachandran fraction are NOT computed here and so are not offered as gates. Skips "
              "seed-*/ copies of the same prediction. A missing number is never read as zero: a "
              "structure that lacks a metric the gate uses is dropped and says so.",
    ),
    "combine_targets": dict(
        category="filter", wired=True, gpu=False, uses_script="combine_targets.py", multi_input=True,
        summary="The AND-gate: one design, several targets, ranked by its WEAKEST side. Takes two or "
                "more predictor stages and passes only designs whose worst target passes.",
        best_for=["dual_target", "validation"],
        params=dict(dirs="LABEL=PATH per target, at least twice (filled by the chain)",
                    designed_chains="default B",
                    metric="iptm|plddt|ptm|ranking_score, default iptm",
                    min_weakest="a design passes only if its weakest side is at least this "
                                "(0 = report only)",
                    fail_if_empty="true to exit non-zero when nothing passes. Nothing can follow the AND-gate today, so the chain never sets this for you; pass it by hand if you are reading the exit code",
                    top_n="keep at most this many by weakest side (0 = all)"),
        outputs="combined.tsv (one row per design, every target plus the weakest side), summary.json",
        notes="pipeline_bdark's stage 4.6b. Ranking by the mean, or reporting each target's best "
              "number, is the mistake it exists to prevent: two best numbers can come from two "
              "different designs' models and describe no single molecule. A design missing on one "
              "side is incomplete, never a pass. It is a terminal stage: what follows is a person "
              "reading the table.",
    ),
}

#: Tools whose adapter needs a binary copied into the user's own space by `launch.py setup-bin`.
LOCAL_BIN = {name: t["needs_local_bin"] for name, t in REGISTRY.items() if t.get("needs_local_bin")}



# ---------------------------------------------------------------------------- walltime
#: Default `--time` per tool, applied by core.render_sbatch.
#:
#: One number in the profile's `slurm` block served every tool, so a four minute rfd3 asked for
#: twelve hours on an a6000. That is not wasted compute (SLURM bills what you use) but it is a
#: worse queue position: the scheduler backfills short jobs into gaps that a twelve hour
#: reservation does not fit in, so every small job waited for a slot sized for the largest
#: imaginable one.
#:
#: Each number is the measured smoke time with a real campaign's worth of room on top. They are
#: deliberately loose, because the two mistakes are not symmetric: a slot lost costs minutes, a
#: walltime that kills a job at 95% costs the whole run. Order of precedence, loosest first:
#: the profile's slurm/cpu_slurm block, then this table, then `tools.<tool>.time` in the profile,
#: then `--time` on the command line.
WALLTIME = {
    # CPU utilities: seconds to minutes on real pools
    "seqkit": "00:30:00",
    "mmseqs2": "02:00:00",
    "cdhit": "02:00:00",
    "filter_backbones": "00:30:00",
    "filter_seqs": "00:30:00",
    "filter_structures": "00:30:00",
    "combine_targets": "00:30:00",
    # sequence design: 1 s for 2 sequences, so thousands stay well inside
    "mpnn": "02:00:00",
    "raygun": "02:00:00",
    # scoring and analysis
    "pyrosetta": "04:00:00",        # 37 s to init; your script decides the rest
    "protonpotts": "04:00:00",      # 195 structures on an a5000
    "protonpotts_design": "06:00:00",
    "novelty": "04:00:00",          # ESMFold v1 plus foldseek per sequence
    "rfd4_evaluate": "04:00:00",
    # structure prediction: model load dominates a small job, the pool dominates a real one
    "esmfold2": "06:00:00",
    "boltz": "06:00:00",
    "alphafast": "06:00:00",
    "af3": "08:00:00",
    "colabfold": "08:00:00",        # MSA then fold
    "rfaa": "08:00:00",             # 4 min 47 s on crambin; a real complex is far slower
    # backbone generation: minutes per design, and a job is a batch of them
    "rfd1": "06:00:00",
    "rfd3": "06:00:00",
    "rfd4": "06:00:00",
    "rfdesign": "06:00:00",
    "rfd4_search": "08:00:00",      # beam search refolds at every step
    # campaigns: these are meant to run for hours, and bindcraft needed 50 min for 2 designs
    "mosaic": "08:00:00",
    "colabdesign": "08:00:00",
    "boltzgen": "08:00:00",
    "bindcraft": "16:00:00",
    "bindcraft2": "16:00:00",
    "evopro": "16:00:00",
}

for _t, _w in WALLTIME.items():
    REGISTRY[_t]["walltime"] = _w

#: What to DO when `health` says a tool is blocked or missing, as facts rather than prose.
#:
#: `health` can say a path is unreadable and who owns it, because it asks the cluster. What it cannot
#: know is whether the thing has an install script, whether this user can fix it alone, or whether it
#: belongs to the lab at all. That is what this table carries, and `plain/advice.py` turns the two
#: halves into one sentence a lab member can act on.
#:
#:   owner_kind  lab     built by a lab member in the group space: its owner can re-run the install
#:               foreign another group's or Duke OIT's install: not ours to fix
#:               module  an environment module, loaded with `module load`, not a directory we own
#:   install     the job in the lab's toolbox copy (bd_kit/maintenance/) that builds it. Those
#:               scripts are NOT in this kit on purpose: an install is a compute-node job, run by
#:               whoever owns the install directory.
#:   self_fix    a command THIS user can run themselves, right now, to fix it
#:   note        one clause appended to the action, where the install has a quirk that changes it
#:
#: A tool absent from this table is not a mistake: it gets the generic action for its status, which is
#: still true. An invented install script would not be.
ACCESS = {
    "rfd1": dict(owner_kind="lab"),
    "rfd3": dict(owner_kind="lab"),
    "rfd4": dict(owner_kind="lab", install="maintenance/create_rfd4_env.sbatch"),
    "rfd4_search": dict(owner_kind="lab", install="maintenance/create_rfd4_env.sbatch"),
    "rfd4_evaluate": dict(owner_kind="lab", install="maintenance/create_rfd4_env.sbatch"),
    "rfdesign": dict(owner_kind="lab", install="maintenance/create_rfdesign_env.sbatch"),
    "bindcraft": dict(owner_kind="lab", note="never pip-install into this env, it is shared"),
    "bindcraft2": dict(owner_kind="lab"),
    "colabdesign": dict(owner_kind="lab", note="it rides the shared BindCraft conda env"),
    "mosaic": dict(owner_kind="lab"),
    "boltzgen": dict(owner_kind="lab", install="maintenance/add_boltzgen_to_boltz_venv.sbatch"),
    "boltz": dict(owner_kind="lab", install="maintenance/create_boltz_venv.sbatch"),
    "mpnn": dict(owner_kind="lab"),
    "af3": dict(owner_kind="lab"),
    "alphafast": dict(owner_kind="lab"),
    "esmfold2": dict(owner_kind="lab", note="it runs offline against a pinned model; the pin lives in the lab's shared esmfold2_module, not in your profile"),
    "colabfold": dict(owner_kind="module", note="it is the Duke OIT module ColabFold/1.5.5, so there is "
                                                "nothing of ours to repair: check `module avail` on a node"),
    "rfaa": dict(owner_kind="lab", install="maintenance/create_rfaa_env.sbatch",
                 note="its code, weights and sequence DBs are the WieheLab copy, used in place"),
    "pyrosetta": dict(owner_kind="foreign", ask_lab="the path to the PyRosetta conda env",
                      note="it runs in another dhvi member's conda env, not an install of ours"),
    "protonpotts": dict(owner_kind="lab", install="maintenance/create_protonpotts_venv.sbatch",
                        ask_lab="the path to the HBPLUS build",
                        note="it also needs HBPLUS, which belongs to another group and is run in place"),
    "protonpotts_design": dict(owner_kind="lab", install="maintenance/create_protonpotts_venv.sbatch",
                               ask_lab="the path to the HBPLUS build"),
    "novelty": dict(owner_kind="lab", install="maintenance/create_novelty_env.sbatch",
                    note="that job also downloads about 8 GB of weights and four reference databases"),
    "evopro": dict(owner_kind="lab", install="maintenance/create_evopro_env.sbatch"),
    "raygun": dict(owner_kind="lab", install="maintenance/create_raygun_env.sbatch"),
    "filter_backbones": dict(owner_kind="lab", self_fix="python launch.py push"),
    "filter_seqs": dict(owner_kind="lab", self_fix="python launch.py push"),
    "filter_structures": dict(owner_kind="lab", self_fix="python launch.py push"),
    "combine_targets": dict(owner_kind="lab", self_fix="python launch.py push"),
    "mmseqs2": dict(owner_kind="foreign", self_fix="python launch.py setup-bin --yes"),
    "cdhit": dict(owner_kind="foreign", self_fix="python launch.py setup-bin --yes"),
    "seqkit": dict(owner_kind="foreign", self_fix="python launch.py setup-bin --yes"),
}


#: Tools whose adapter runs a script out of this repo's own `scripts/`, which `launch.py push` puts
#: on the cluster. The plan checks that the file is there, so "you have not pushed yet" is a
#: precondition with a name instead of a job that dies in its first second.
USES_SCRIPT = {name: t["uses_script"] for name, t in REGISTRY.items() if t.get("uses_script")}

#: Stages that read SEVERAL earlier stages instead of one. `plain/chain.py` lets their `after` be a
#: list, and nothing else in a chain may be.
MULTI_INPUT = sorted(name for name, t in REGISTRY.items() if t.get("multi_input"))

#: The three steps every funnel in this lab has, in order. `plain/pipeline.py` builds a pipeline out
#: of these roles rather than out of a bare list of tool names, which is what makes a pipeline
#: editable: swapping the backbone step for another generator is a choice inside one role, not a
#: different pipeline.
ROLES = ("backbone", "sequence", "structure")
ROLE_CATEGORIES = {"backbone": ("backbone",), "sequence": ("sequence",), "structure": ("structure",)}


def by_role(role):
    """Wired tools that can fill one of the three fundamental steps, in catalogue order."""
    cats = ROLE_CATEGORIES.get(role, ())
    return sorted(n for n, t in REGISTRY.items()
                  if t.get("wired") and t.get("category") in cats and not t.get("driver"))


def filters():
    """Wired filter stages, in catalogue order."""
    return sorted(n for n, t in REGISTRY.items() if t.get("wired") and t.get("category") == "filter")

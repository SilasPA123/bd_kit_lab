"""Typed parameter schema for every wired tool.

`registry.py` describes parameters in prose for a human reading the catalogue ("int, default 10").
That is useless for building a form: a GUI needs the type, the default, the choices, the bounds and
whether the value is a file to upload. This module carries that, one entry per parameter, and it is
the only thing `ui/` needs in order to render a form for a tool it knows nothing about.

Rules that keep this file honest (all three are enforced by tests/unit/test_schema.py):

1. The parameters listed here are exactly the parameters the adapter reads. The test parses
   `adapters.py` and compares, so a new `p.get("foo")` fails the suite until `foo` is described here.
2. A default written here must BE the adapter's default. The test renders the sbatch twice, once with
   the parameter absent and once with it set to this default, and requires the two to be identical.
   The adapters keep their own defaults; nothing here is a second source of truth.
3. Nothing here changes a rendered script. `tests/snapshots/*.sbatch` must stay byte-identical.

Types:
  str      one line of text
  int      whole number, `min`/`max` when the tool really has bounds
  float    decimal number
  bool     rendered as a checkbox; sent as the string "true" or "false", which is what adapters test
  choice   one of `choices`
  range    two numbers as "lo-hi", e.g. the rfd4 binder length "50-120"
  csvlist  comma-separated list, no spaces
  file     one input file, uploaded when it exists locally (see `upload`)
  dir      one input directory, uploaded whole when it exists locally
  raw      free-form text passed to a command line after shell quoting; the GUI must mark it as such

Flags:
  required            the tool fails without it. Where a tool needs one of two parameters, both are
                      marked `one_of` instead, naming the group.
  upload              the parameter is in the adapter's FILE_PARAMS, so a local path is uploaded into
                      the run's inputs/ and rewritten to the remote path.
  tier                "basic" (always shown) or "advanced" (behind a fold).
  from_profile        the default comes from cluster_profile.json, not from here. Left empty means
                      "use the profile value".
  conditional         the default only takes effect on one branch of the adapter, so setting it
                      explicitly is NOT equivalent to leaving it out. Excluded from rule 2.
  role / syntax       what the value MEANS, for the structure viewer: role="structure" is the file to
                      draw, role="hotspots" a residue list the person can click out of it,
                      role="chains" the chains to design, role="chain"/"resrange" the rfd4 pair.
                      role="contigs" is a contig string built from a chain range plus a binder length,
                      role="segments" a list of kept target ranges.
                      `syntax` says how THAT tool spells the value: "bracket" is rfd1's `[A30,A33]`,
                      "plain" is rfd4's `A56,A115`, "rfd_binder" is `[A1-100/0 60-80]` and "comma" is
                      `A17-60,A70-131`. Getting this wrong would write a job that runs and quietly
                      ignores the field, so it is per parameter and never guessed.
"""

# Tools that are wired in the registry but have no adapter: they drive other tools instead of
# rendering a job of their own, so there is no form to generate.
DRIVERS = ("optimize_mpnn",)


def P(type, help, required=False, one_of=None, default=None, from_profile=False, choices=None,
      min=None, max=None, step=None, tier="basic", upload=False, placeholder=None, conditional=False,
      role=None, syntax=None):
    d = dict(type=type, help=help, tier=tier)
    if role:
        d["role"] = role
    if syntax:
        d["syntax"] = syntax
    if required:
        d["required"] = True
    if one_of:
        d["one_of"] = one_of
    if default is not None:
        d["default"] = default
    if from_profile:
        d["from_profile"] = True
    if choices:
        d["choices"] = list(choices)
    for k, v in (("min", min), ("max", max), ("step", step), ("placeholder", placeholder)):
        if v is not None:
            d[k] = v
    if upload:
        d["upload"] = True
    if conditional:
        d["conditional"] = True
    return d


_EXTRA = P("raw", "Extra arguments appended to the command line, as written.", tier="advanced")
_HYDRA = P("raw", "Extra hydra overrides, as key=value pairs.", tier="advanced",
           placeholder="diffuser.T=25")

SCHEMA = {
    # ------------------------------------------------------------------ backbone
    "rfd1": dict(
        pdb=P("file", "Input structure the contigs refer to.", required=True, upload=True,
              role="structure"),
        contigs=P("str", "RFdiffusion contig string. Residue numbers are the input PDB's own.",
                  required=True, placeholder="[A1-100/0 60-80]",
                  role="contigs", syntax="rfd_binder"),
        hotspots=P("str", "Target residues the binder should contact.", placeholder="[A30,A33]",
                   role="hotspots", syntax="bracket"),
        num_designs=P("int", "Backbones to generate.", default=10, min=1, max=1000),
        extra=_HYDRA,
    ),
    "rfd3": dict(
        spec=P("file", "RFD3 JSON spec, in RFD3's own syntax.", required=True, upload=True),
        pdb=P("file", "Structure the spec points at. Given here, every spec entry is repointed at the "
                      "uploaded copy, whose path cannot be known before the upload.", upload=True,
              role="structure"),
        n_batches=P("int", "Sampling batches. Each writes one structure.", default=10, min=1, max=1000),
        step_scale=P("float", "Sampler step scale. Lower gives more diverse backbones.",
                     default=3.0, step=0.1, tier="advanced"),
        gamma_0=P("float", "Sampler gamma_0.", default=0.2, step=0.05, tier="advanced"),
        extra=_HYDRA,
    ),
    "rfd4": dict(
        mode=P("choice", "generate makes new backbones, partial re-runs part of the trajectory of an "
                         "existing one, inverse_folding designs a sequence for a fixed backbone.",
               default="generate", choices=("generate", "partial", "inverse_folding")),
        target=P("file", "Target PDB or CIF. The binder spec is then written inside the job, so it "
                         "refers to the uploaded copy. Alternative to inputs.", upload=True, one_of="input",
                 role="structure"),
        inputs=P("dir", "A ready spec, an annotated CIF, or a directory holding them. A directory is "
                        "uploaded whole, so relative paths inside a spec still resolve. Alternative to target.",
                 upload=True, one_of="input"),
        spec=P("str", "Name of the spec YAML inside `inputs`, when inputs is a directory.",
               placeholder="vhh.yaml"),
        chain=P("str", "Target chain, used when building the spec from `target`.", default="A",
                role="chain"),
        residues=P("str", "Target residue range to keep. Defaults to the whole chain.", placeholder="17-131",
                   role="resrange"),
        target_contig=P("str", "Raw target tokens, instead of chain plus residues.",
                        placeholder="A17-60,A70-131", tier="advanced",
                        role="segments", syntax="comma"),
        split_breaks=P("bool", "Make each continuous run of the target its own chain. For targets with "
                               "missing loops, which the RFD4 validator otherwise rejects.", default="false"),
        min_seg=P("int", "With split_breaks, the shortest run kept as a chain.", default=10,
                  min=1, tier="advanced"),
        hotspots=P("str", "Target residues the binder should contact, in the input's own numbering.",
                   placeholder="A56,A115", role="hotspots", syntax="plain"),
        hotspot_atoms=P("str", "Hotspots at atom level instead of residue level.", tier="advanced"),
        binder_len=P("range", "Binder length, as a range.", default="50-120"),
        name=P("str", "Name written into the generated spec.", default="binder", tier="advanced"),
        no_seq=P("bool", "Leave the sequence out of the spec (backbone only).", default="false",
                 tier="advanced"),
        num_replicates=P("int", "Designs per input.", default=8, min=1),
        batch_size=P("int", "Designs per batch. Use 1 for the longest input you have.", default=8, min=1),
        recycle=P("str", "recycle_strategy override. Defaults to medium/front_loaded for binders and "
                         "medium/flat for inverse folding.", placeholder="medium/front_loaded"),
        task=P("str", "Task family, which picks the default recycle strategy.", default="ppi",
               tier="advanced"),
        nsteps=P("int", "Sampling steps.", min=1, placeholder="60"),
        fraction=P("float", "partial mode: fraction of the trajectory re-run.", default=0.3,
                   min=0.0, max=1.0, step=0.05),
        t_backbone=P("float", "partial mode: explicit backbone time, used together with t_latent "
                              "instead of fraction.", tier="advanced"),
        t_latent=P("float", "partial mode: explicit latent time, used together with t_backbone.",
                   tier="advanced"),
        tsr_k=P("float", "inverse_folding: sequence sampling temperature.", placeholder="4"),
        tsr_k_bb=P("float", "Backbone sampling temperature.", tier="advanced"),
        metrics=P("csvlist", "Metric tags to compute. Refolding tags need the AF3 oracle, which is not "
                             "installed. Empty means no metrics.", placeholder="ppi_refolding"),
        seed=P("int", "Random seed. Left empty, the tool picks one.", tier="advanced"),
        save_chain_of_interest=P("bool", "Write the binder chain on its own as well.", default="false",
                                 tier="advanced"),
        compile=P("bool", "Keep the torch.compile warm-up. Off by default because it costs minutes and "
                          "only pays back on long runs.", default="false", tier="advanced"),
        config=P("file", "A full experiment YAML, run through hydra's --config-path.", upload=True,
                 tier="advanced"),
        extra=_HYDRA,
    ),
    "rfd4_search": dict(
        preset=P("str", "inference_experiment to run. sm_binder_hbond_search needs no oracle; "
                        "inference_beam_example needs AF3.", one_of="recipe",
                 placeholder="sm_binder_hbond_search"),
        config=P("file", "A full experiment YAML with a search block, instead of a preset.",
                 upload=True, one_of="recipe"),
        target=P("file", "As for rfd4.", upload=True, one_of="input", role="structure"),
        inputs=P("dir", "As for rfd4.", upload=True, one_of="input"),
        spec=P("str", "Name of the spec YAML inside `inputs`.", placeholder="vhh.yaml"),
        chain=P("str", "Target chain.", default="A"),
        residues=P("str", "Target residue range.", placeholder="17-131", role="resrange"),
        target_contig=P("str", "Raw target tokens.", tier="advanced", role="segments", syntax="comma"),
        split_breaks=P("bool", "Split the target at chain breaks.", default="false"),
        min_seg=P("int", "Shortest run kept as a chain.", default=10, min=1, tier="advanced"),
        hotspots=P("str", "Target residues to contact.", placeholder="A56,A115",
                   role="hotspots", syntax="plain"),
        hotspot_atoms=P("str", "Atom-level hotspots.", tier="advanced"),
        binder_len=P("range", "Binder length.", default="50-120"),
        name=P("str", "Name written into the generated spec.", default="binder", tier="advanced"),
        no_seq=P("bool", "Backbone-only spec.", default="false", tier="advanced"),
        num_replicates=P("int", "Designs per input.", default=8, min=1),
        batch_size=P("int", "Designs per batch.", default=8, min=1),
        recycle=P("str", "recycle_strategy override.", placeholder="medium/front_loaded"),
        task=P("str", "Task family.", default="ppi", tier="advanced"),
        nsteps=P("int", "Sampling steps.", min=1),
        tsr_k_bb=P("float", "Backbone sampling temperature.", tier="advanced"),
        metrics=P("csvlist", "Metric tags. Oracle tags are unavailable.", placeholder="ppi_refolding"),
        seed=P("int", "Random seed.", tier="advanced"),
        save_chain_of_interest=P("bool", "Write the binder chain on its own.", default="false",
                                 tier="advanced"),
        compile=P("bool", "Keep the torch.compile warm-up.", default="false", tier="advanced"),
        extra=_HYDRA,
    ),
    "rfd4_evaluate": dict(
        inputs=P("dir", "Folder of structures to score.", required=True, upload=True),
        metrics=P("csvlist", "Metric tags to compute.", required=True,
                  placeholder="interchain_interactions"),
        extra=_HYDRA,
    ),
    "bindcraft": dict(
        settings=P("file", "Target settings JSON. Its paths must be absolute: the job runs from the "
                           "install directory, so relative paths resolve there and not in your run.",
                   required=True, upload=True),
        advanced=P("file", "Advanced settings JSON.", required=True, upload=True),
        filters=P("file", "Filters JSON. Left out, BindCraft uses its own default set.", upload=True),
        pdb=P("file", "The target structure. Given here it is uploaded and the settings file's "
                      "starting_pdb is repointed at the uploaded copy, in the script you review, so "
                      "a local file or one fetched by accession works. Left out, whatever path the "
                      "settings already name is used as it is.",
              upload=True, role="structure"),
        script=P("choice", "bindcraft.py is single target; bindcraft_dual.py is the dual-target driver.",
                 default="bindcraft.py", choices=("bindcraft.py", "bindcraft_dual.py")),
    ),
    "bindcraft2": dict(
        config=P("file", "Campaign JSON, run through the `design` subcommand.", upload=True,
                 one_of="invocation"),
        pdb=P("file", "The target structure, uploaded and written into the campaign's target_path, "
                      "in the script you review. Only with a config, and only when that config "
                      "names exactly one target: one file cannot say which of two it replaces, so "
                      "the job refuses instead of repointing the first.",
              upload=True, role="structure"),
        args=P("raw", "Full argument string for the CLI instead of a campaign JSON.",
               one_of="invocation", placeholder="--help"),
        extra=_EXTRA,
    ),
    "mosaic": dict(
        script=P("file", "Python script to run. Mosaic is a library, not a CLI: you write this. "
                         "$OUT is exported for it.", required=True, upload=True),
        data=P("dir", "Folder of inputs, uploaded whole and exported as $DATA.", upload=True),
        args=P("raw", "Arguments passed to your script."),
    ),
    "colabdesign": dict(
        script=P("file", "Python script to run. ColabDesign is a library: you write this.",
                 required=True, upload=True),
        args=P("raw", "Arguments passed to your script."),
        source_tree=P("bool", "Put the shared ColabDesign checkout on PYTHONPATH instead of using the "
                              "copy installed in the env. That checkout still calls np.int and breaks "
                              "on import, so leave this off unless you need it.",
                      default="false", tier="advanced"),
    ),
    "boltzgen": dict(
        dir=P("dir", "Folder holding the spec and everything it names by relative path. Uploaded "
                     "whole, so a spec's relative paths still resolve.", upload=True),
        spec=P("str", "Spec YAML, inside `dir`. Giving it is what selects the structured form.",
               one_of="invocation", placeholder="spec.yaml"),
        args=P("raw", "Full argument string instead of the structured form.", one_of="invocation",
               placeholder="--help"),
        mode=P("choice", "run designs; check only annotates the target (cheap, CPU) and writes a CIF "
                         "whose B-factor 80 marks binding residues.",
               default="run", choices=("run", "check")),
        protocol=P("str", "Design protocol.", default="nanobody-anything"),
        num_designs=P("int", "Designs to generate.", default=100, min=1),
        budget=P("int", "Sampling budget per design.", default=20, min=1),
        cache=P("str", "Weights cache directory, if not the profile's.", tier="advanced"),
        extra=_EXTRA,
    ),
    "rfdesign": dict(
        mode=P("choice", "hallucinate scaffolds a motif; inpaint fills in or resamples part of a "
                         "structure.", default="hallucinate", choices=("hallucinate", "inpaint")),
        pdb=P("file", "Input structure.", required=True, upload=True, role="structure"),
        mask=P("str", "hallucinate: segments to build, with the motif kept.",
               placeholder="15,A119-140,15,A63-82,5"),
        contigs=P("str", "inpaint: the contig spec. Also usable in hallucinate, with len.",
                  placeholder="A25-50,10,A61-79", role="segments", syntax="comma"),
        len=P("str", "hallucinate with contigs: total length or range.", placeholder="80-100"),
        num=P("int", "Designs to generate.", default=1, min=1, conditional=True),
        steps=P("str", "Optimisation schedule.", default="g600", tier="advanced"),
        receptor=P("file", "Receptor chain kept fixed during hallucination.", upload=True),
        exclude_aa=P("str", "Amino acids to forbid, as one-letter codes.", placeholder="C",
                     tier="advanced"),
        force_aa=P("str", "Positions forced to a given residue.", tier="advanced"),
        extra=_EXTRA,
    ),
    # ------------------------------------------------------------------ sequence
    "mpnn": dict(
        pdb=P("file", "A PDB file, or a directory of them: every .pdb inside is designed.", role="structure",
              required=True, upload=True),
        chains=P("str", "Chains to design, comma-separated. The rest is kept fixed.", role="chains",
                 required=True, placeholder="A,B"),
        num_seqs=P("int", "Sequences per backbone.", default=8, min=1, max=1000),
        temp=P("float", "Sampling temperature. Higher gives more diversity and worse recovery.",
               default=0.2, min=0.0, max=1.0, step=0.05),
        backbone_noise=P("float", "Noise added to the backbone before design.", default=0.1,
                         min=0.0, max=1.0, step=0.05),
        seed=P("int", "Random seed.", default=37),
        soluble=P("bool", "Use the soluble weights. Usually right for de novo binders.",
                  default="false"),
        fixed_positions_jsonl=P("file", "Positions to keep as they are.", upload=True, tier="advanced"),
        bias_aa_jsonl=P("file", "Per-amino-acid bias. Biasing against alanine did not move the "
                                "alanine content measurably; the fixed-position heuristic was the cause.",
                        upload=True, tier="advanced"),
        tied_positions_jsonl=P("file", "Positions tied across chains, for homo-oligomers.",
                               upload=True, tier="advanced"),
        bias_by_res_jsonl=P("file", "Per-position, per-amino-acid bias.", upload=True, tier="advanced"),
        extra=_EXTRA,
    ),
    "protonpotts_design": dict(
        indir=P("dir", "Folder of complexes to redesign.", required=True, upload=True),
        names=P("csvlist", "Only these structures, by name. Empty means all of them."),
        binder_chain=P("str", "Chain that is redesigned.", default="B"),
        lambdas=P("csvlist", "Weights on the pH term.", default="0.3,0.5,0.7,0.9"),
        centers=P("csvlist", "Protonation centres, one per state.", default="HIS-P,HIS-P"),
        seed=P("int", "Random seed.", default=0),
    ),
    # ----------------------------------------------------------------- structure
    "af3": dict(
        inputs=P("dir", "Directory of AF3 JSON inputs, laid out as <dir>/<name>/<name>_seqN.json. "
                        "`launch.py make-inputs` writes this from a ProteinMPNN FASTA.",
                 required=True, upload=True),
        target_pdb=P("file", "Fold every design against the target chain of THIS structure instead "
                             "of the backbone the sequences were designed on. It is how a "
                             "dual-target chain folds one sequence set against a second target, "
                             "which has no backbone of its own in the run. A local file is "
                             "uploaded with the run; a path already on the cluster is used as "
                             "given. Read by the chain's input builder, not by this tool.",
                     placeholder="/hpc/.../lov2.pdb or targets/lov2.pdb", tier="advanced",
                     conditional=True, upload=True),
        target_chain=P("str", "Which chain of target_pdb is the target.", default="A",
                       tier="advanced", conditional=True),
        num_samples=P("int", "Diffusion samples per seed.", default=5, min=1, max=50),
        no_msa=P("bool", "Skip the data pipeline. Only correct when the JSON already carries its MSA, "
                         "for example from the target MSA cache.", default="false"),
    ),
    "alphafast": dict(
        inputs=P("dir", "Same layout as af3.", required=True, upload=True),
        target_pdb=P("file", "Fold every design against the target chain of THIS structure instead "
                             "of the backbone the sequences were designed on. It is how a "
                             "dual-target chain folds one sequence set against a second target, "
                             "which has no backbone of its own in the run. A local file is "
                             "uploaded with the run; a path already on the cluster is used as "
                             "given. Read by the chain's input builder, not by this tool.",
                     placeholder="/hpc/.../lov2.pdb or targets/lov2.pdb", tier="advanced",
                     conditional=True, upload=True),
        target_chain=P("str", "Which chain of target_pdb is the target.", default="A",
                       tier="advanced", conditional=True),
        num_samples=P("int", "Diffusion samples per seed.", default=5, min=1, max=50),
        no_msa=P("bool", "Skip the MSA stage and fold from the JSON as given.", default="false"),
    ),
    "esmfold2": dict(
        inputs=P("dir", "Same AF3-format JSON layout as af3.", required=True, upload=True),
        target_pdb=P("file", "Fold every design against the target chain of THIS structure instead "
                             "of the backbone the sequences were designed on. It is how a "
                             "dual-target chain folds one sequence set against a second target, "
                             "which has no backbone of its own in the run. A local file is "
                             "uploaded with the run; a path already on the cluster is used as "
                             "given. Read by the chain's input builder, not by this tool.",
                     placeholder="/hpc/.../lov2.pdb or targets/lov2.pdb", tier="advanced",
                     conditional=True, upload=True),
        target_chain=P("str", "Which chain of target_pdb is the target.", default="A",
                       tier="advanced", conditional=True),
        designed_chains=P("str", "Chains treated as designed, comma-separated.", default="A"),
        num_loops=P("int", "Refinement loops.", default=3, min=1),
        num_sampling_steps=P("int", "Sampling steps.", default=50, min=1),
        num_diffusion_samples=P("int", "Diffusion samples.", default=1, min=1),
        seed=P("int", "Random seed.", default=0),
        revision=P("str", "Pinned ESMFold2 revision. Empty uses the profile's pin, which exists "
                          "because upstream's current revision cannot be loaded by the installed "
                          "transformers.", from_profile=True, tier="advanced"),
        esmc_path=P("str", "Absolute snapshot directory for ESMC-6B. A repo id would follow upstream's "
                           "moving main and silently random-initialise the trunk.",
                    from_profile=True, tier="advanced"),
        allow_download=P("bool", "Let the job reach Hugging Face. Off by default: an online run "
                                 "rewrites refs/main in a cache shared with other pipelines.",
                         default="false", tier="advanced"),
    ),
    "boltz": dict(
        data=P("file", "Boltz input, in Boltz's own YAML or FASTA format. The AF3 JSON that "
                       "make-inputs writes does NOT work here.", required=True, upload=True),
        checkpoint=P("file", "Model checkpoint, if not the profile's.", upload=True, tier="advanced"),
        diffusion_samples=P("int", "Samples per input.", default=1, min=1),
        recycling_steps=P("int", "Recycling steps.", default=3, min=0),
        sampling_steps=P("int", "Sampling steps.", default=200, min=1),
        step_scale=P("float", "Sampler step scale.", tier="advanced"),
        output_format=P("choice", "Structure format written.", default="mmcif",
                        choices=("mmcif", "pdb")),
        accelerator=P("choice", "Compute device.", default="gpu", choices=("gpu", "cpu"),
                      tier="advanced"),
        seed=P("int", "Random seed."),
        extra=P("raw", "Extra boltz flags. The adapter never passes --use_msa_server, which would "
                       "upload your sequences to a public server; add it here only if you mean it.",
                tier="advanced"),
    ),
    "colabfold": dict(
        inputs=P("file", "FASTA, or a directory of them.", required=True, upload=True),
        msa_mode=P("choice", "single_sequence is right for designed binders. Every mmseqs2 mode sends "
                             "the sequences to the public server api.colabfold.com.",
                   default="single_sequence",
                   choices=("single_sequence", "mmseqs2_uniref", "mmseqs2_uniref_env")),
        allow_msa_server=P("bool", "Required to confirm an mmseqs2 mode, which uploads your sequences "
                                   "to a public server. The run is refused without it.",
                           default="false"),
        model_type=P("choice", "auto picks by input: ptm for one chain, multimer for several.",
                     default="auto",
                     choices=("auto", "alphafold2_ptm", "alphafold2_multimer_v3")),
        num_models=P("int", "Models per input.", default=5, min=1, max=5),
        num_recycle=P("int", "Recycles.", default=3, min=0),
        num_seeds=P("int", "Seeds per model.", default=1, min=1),
        extra=_EXTRA,
    ),
    "rfaa": dict(
        fasta=P("file", "One protein chain, run through the repo's `protein` config. Give this or a "
                        "config, not both.", upload=True, one_of="invocation"),
        config=P("file", "Your own hydra config. Files it names must be absolute cluster paths: they "
                         "are not uploaded.", upload=True, one_of="invocation"),
        job_name=P("str", "Job name, used in the output paths.", default="rfaa"),
        max_cycle=P("int", "Recycles through the network.", default=4, min=1),
        num_cpus=P("int", "CPUs for the MSA stage, which is the slow part.", default=4, min=1),
        mem_gb=P("int", "Memory for the MSA stage, in GB.", default=32, min=1),
        signalp=P("choice", "skip uses a no-op stand-in, so no signal peptide is trimmed, which is "
                            "right for designed binders. real needs DTU's licence registered.",
                  default="skip", choices=("skip", "real"), tier="advanced"),
        extra=_HYDRA,
    ),
    # ------------------------------------------------------------------- optimize
    "evopro": dict(
        workdir=P("dir", "Folder with evopro.yaml, af2.flags, mpnn_evopro.yaml, json.flags and "
                         "seqfile.txt. Uploaded whole and copied into the run.",
                  required=True, upload=True),
        config=P("str", "Config file inside the workdir.", default="evopro.yaml"),
        skip_json=P("bool", "Skip generate_json.py because residue_specs.json already exists.",
                    default="false"),
        extra=_EXTRA,
    ),
    "raygun": dict(
        fasta=P("file", "Template FASTA. Only the first record is used, and it needs at least 50 "
                        "residues, which a precheck enforces before the job is sent.",
                required=True, upload=True),
        minlength=P("int", "Shortest sample.", required=True, min=1),
        maxlength=P("int", "Longest sample.", required=True, min=1),
        noise=P("float", "Noise ratio applied in the latent space.", default="0.1", step=0.05),
        num_samples=P("int", "Samples to generate before ranking.", default="50", min=1),
        sample_ratio=P("float", "Oversampling ratio.", default="10"),
        model=P("choice", "Model size.", default="8.8M", choices=("8.8M", "4.4M")),
        numcycles=P("int", "Generation cycles.", default="1", min=1),
        randomize_noise=P("bool", "Draw a new noise ratio per sample.", default="false"),
        penalizerepeats=P("bool", "Penalise repeated residues.", default="false"),
        extra=_EXTRA,
    ),
    # ------------------------------------------------------------------- scoring
    "protonpotts": dict(
        indir=P("dir", "Folder of complexes to score.", required=True, upload=True),
        binder_chain=P("str", "Chain scored as the binder.", default="B"),
        glob=P("str", "Which files in the folder to read.", default="*.cif"),
        limit=P("int", "Score only the first N structures.", min=1),
        controls=P("csvlist", "Structure names treated as controls."),
    ),
    "novelty": dict(
        fasta=P("file", "Designs as FASTA. Score the binder sequence alone, never a complex.",
                upload=True, one_of="input"),
        csv=P("file", "Designs as a name,sequence CSV, instead of a FASTA.", upload=True,
              one_of="input"),
        threads=P("int", "Threads for the search stage.", default=8, min=1),
        cov_min=P("float", "Minimum coverage for a hit to count.", default=0.7, min=0.0, max=1.0,
                  step=0.05),
        skip_fold=P("bool", "Skip the structure stage and score on sequence only.", default="false"),
    ),
    "pyrosetta": dict(
        script=P("file", "Python script to run. PyRosetta is a library: you write this. $OUT is "
                         "exported for it.", required=True, upload=True),
        args=P("raw", "Arguments passed to your script."),
    ),
    # ------------------------------------------------------------------ utilities
    "mmseqs2": dict(
        args=P("raw", "Full mmseqs argument string. $IN is your uploaded file and $OUT the run's "
                      "output directory.", required=True, placeholder="easy-cluster $IN $OUT/clu tmp"),
        infile=P("file", "Input file, exported as $IN.", upload=True),
    ),
    "cdhit": dict(
        args=P("raw", "Full cd-hit argument string.", required=True,
               placeholder="-i $IN -o $OUT/clust -c 0.9"),
        infile=P("file", "Input file, exported as $IN.", upload=True),
    ),
    # ------------------------------------------------------------------- filter
    # A filter has no "extra" parameter on purpose. Everything it does is a threshold, and a free-text
    # escape hatch on a stage whose whole job is to be arguable would hide the one thing that has to
    # stay visible: what was dropped and why.
    "filter_backbones": dict(
        in_dir=P("dir", "Backbones to filter, PDB or CIF. Filled by the chain when this follows a "
                        "generator.", required=True, upload=True),
        hotspots=P("str", "Target residues the binder has to touch, in the file's own numbering. "
                          "Empty means nothing is rejected and only the distances are reported.",
                   placeholder="A384,A408"),
        cutoff=P("float", "Contact distance, CA to CA, in angstrom.", default=6.0, min=2.0, max=20.0,
                 step=0.5),
        min_hotspots=P("int", "How many of those hotspots must be contacted. 1 means any of them, "
                              "which is what pipeline_opt_v2 uses: de novo binders commonly bridge "
                              "one or two anchor residues.", default=1, min=1, max=20),
        target_span=P("str", "The range of the target the generator was pointed at, e.g. "
                             "403-546. The hotspots are mapped onto the structures by position, "
                             "which is what makes them mean the same residues after a generator "
                             "hands the target back renumbered (RFD3 does). Filled from the brief.",
                      placeholder="403-546"),
        target_chain=P("str", "Which chain is the target.", default="A"),
        binder_chain=P("str", "Which chain is the binder.", default="B"),
        anchors=P("str", "Binder residues that must themselves sit at the interface.",
                  placeholder="B12,B16", tier="advanced"),
        max_keep=P("int", "Keep at most this many, closest first. 0 keeps everything that passes.",
                   default=0, min=0, max=100000, tier="advanced"),
        fail_if_empty=P("bool", "Exit non-zero when nothing passes, which stops the rest of the chain. The chain sets this on a stage another stage waits for; a filter nothing waits on reports what it found and exits 0.", default="false",
                        tier="advanced"),
    ),
    "filter_seqs": dict(
        in_dir=P("dir", "ProteinMPNN seqs directory. Filled by the chain when this follows mpnn.",
                 required=True, upload=True),
        best_per_backbone=P("int", "Keep this many best-global_score designs per backbone. 1 is "
                                   "opt_v2's stage 2.6; 0 keeps all of them and folds everything.",
                            default=1, min=0, max=100),
        max_aa_pct=P("float", "Reject a design with more than this percent of one residue type. The "
                              "alanine baseline in opt_v2 was 47 to 51 percent.", default=40.0,
                     min=0.0, max=100.0, step=5.0),
        aa=P("str", "Which residue that limit is about.", default="A"),
        min_len=P("int", "Shortest design to keep. 0 = no limit.", default=0, min=0, max=10000,
                  tier="advanced"),
        max_len=P("int", "Longest design to keep. 0 = no limit.", default=0, min=0, max=10000,
                  tier="advanced"),
        max_total=P("int", "Overall cap across all backbones, best global_score first. 0 = no cap.",
                    default=0, min=0, max=100000, tier="advanced"),
        fail_if_empty=P("bool", "Exit non-zero when nothing passes, which stops the rest of the chain. The chain sets this on a stage another stage waits for; a filter nothing waits on reports what it found and exits 0.", default="false",
                        tier="advanced"),
    ),
    "filter_structures": dict(
        in_dir=P("dir", "The predictor's output directory. Filled by the chain.", required=True,
                 upload=True),
        inputs_dir=P("dir", "The predictor's input JSONs. With them this also writes keep_inputs/, "
                            "which is what a second predictor stage reads.", upload=True),
        designed_chains=P("str", "Chain(s) the mean pLDDT is taken over. B is the binder in this "
                                 "kit's own layout.", default="B"),
        min_iptm=P("float", "Minimum ipTM. 0 switches the gate off.", default=0.0, min=0.0, max=1.0,
                   step=0.05),
        min_plddt=P("float", "Minimum mean pLDDT of the designed chain. 0 switches it off.",
                    default=0.0, min=0.0, max=100.0, step=5.0),
        rank_by=P("str", "Which metric orders the survivors.", default="iptm",
                  choices=["iptm", "plddt", "ptm", "ranking_score"]),
        top_n=P("int", "Keep at most this many. 0 keeps everything that passes.", default=0, min=0,
                max=100000),
        min_ptm=P("float", "Minimum pTM. 0 switches it off.", default=0.0, min=0.0, max=1.0,
                  step=0.05, tier="advanced"),
        min_ranking=P("float", "Minimum ranking score, as the predictor wrote it. 0 switches it off.",
                      default=0.0, min=0.0, max=10.0, step=0.1, tier="advanced"),
        no_clash=P("bool", "Drop anything the predictor flagged as clashing.", default="false",
                   tier="advanced"),
        fail_if_empty=P("bool", "Exit non-zero when nothing passes, which stops the rest of the chain. The chain sets this on a stage another stage waits for; a filter nothing waits on reports what it found and exits 0.", default="false",
                        tier="advanced"),
    ),
    "combine_targets": dict(
        dirs=P("raw", "One predictor output directory per target, as LABEL=PATH, space separated. "
                      "Filled by the chain from the predictor stages this one follows.",
               required=True, placeholder="primary=/path/out secondary=/path2/out"),
        metric=P("str", "Which number the weakest side is measured in.", default="iptm",
                 choices=["iptm", "plddt", "ptm", "ranking_score"]),
        min_weakest=P("float", "A design passes only if its WEAKEST target reaches this. 0 reports "
                               "without gating.", default=0.0, min=0.0, max=1.0, step=0.05),
        designed_chains=P("str", "Chain(s) the mean pLDDT is taken over.", default="B"),
        top_n=P("int", "Keep at most this many by weakest side. 0 keeps all that pass.", default=0,
                min=0, max=100000, tier="advanced"),
        fail_if_empty=P("bool", "Exit non-zero when nothing passes. Nothing in this kit can follow the AND-gate yet, so the chain never sets this for you, and the gate reports an empty result and exits 0. Set it by hand if something downstream reads the exit code.", default="false",
                        tier="advanced"),
    ),
    "seqkit": dict(
        args=P("raw", "Full seqkit argument string.", required=True, placeholder="stats $IN"),
        infile=P("file", "Input file, exported as $IN.", upload=True),
    ),
}

# Run-level fields, which belong to the job and not to any tool. The GUI shows these in their own
# section; they are not passed to an adapter. Defaults come from the profile's slurm block.
RUN_FIELDS = dict(
    label=P("str", "Added to the run id, after the tool name.", placeholder="mytarget"),
    cpu=P("bool", "Run on a CPU node. Switches to the cpu_slurm block and asks for no GPU. Setting "
                  "only the partition would ask a CPU node for a GPU, which sbatch refuses.",
          default="false"),
    partition=P("str", "Slurm partition.", from_profile=True),
    gres=P("str", "GPU request, as Slurm spells it.", from_profile=True, placeholder="gpu:a6000:1"),
    time=P("str", "Walltime.", from_profile=True, placeholder="04:00:00"),
    mem=P("str", "Memory.", from_profile=True, placeholder="64G"),
    cpus_per_task=P("int", "CPUs.", from_profile=True),
)


def fields(tool):
    """Parameter schema for one tool, in display order."""
    if tool in DRIVERS:
        raise KeyError("%s is a driver, not a tool with a form" % tool)
    return SCHEMA[tool]


def required(tool):
    return [k for k, v in SCHEMA[tool].items() if v.get("required")]


def one_of_groups(tool):
    """{group name: [param, ...]} for tools that need exactly one of several parameters."""
    groups = {}
    for k, v in SCHEMA[tool].items():
        if v.get("one_of"):
            groups.setdefault(v["one_of"], []).append(k)
    return groups


def defaults(tool):
    """Parameter defaults that this module states outright, as strings, the way params arrive."""
    return {k: str(v["default"]) for k, v in SCHEMA[tool].items()
            if "default" in v and not v.get("from_profile")}


def catalogue():
    """Everything a form generator needs, for every tool, as JSON-serialisable data."""
    from plain.registry import REGISTRY
    from plain import configs
    out = {}
    for tool, params in SCHEMA.items():
        reg = REGISTRY.get(tool, {})
        # `builds` and `no_form` are COMPUTED here and never stored in SCHEMA. `plain/configs.py` is
        # the one place that knows which config files have a form, and a second copy of that list
        # beside the parameter would be the next thing to rot, which is the whole lesson of this
        # repo. The dict is copied rather than tagged in place, because `params` IS the SCHEMA entry.
        shown = {}
        for name, p in params.items():
            if configs.builds(tool, name):
                p = dict(p, builds=True)
            elif (tool, name) in configs.UNSUPPORTED:
                p = dict(p, no_form=configs.UNSUPPORTED[(tool, name)])
            shown[name] = p
        out[tool] = dict(category=reg.get("category"), gpu=reg.get("gpu", True),
                         summary=reg.get("summary", ""), outputs=reg.get("outputs", ""),
                         notes=reg.get("notes", ""), best_for=list(reg.get("best_for", [])),
                         one_of=one_of_groups(tool), params=shown)
    return out

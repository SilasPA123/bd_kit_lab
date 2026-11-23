"""One adapter per wired tool.

Each adapter is `render(p, t, out) -> str` returning bash lines that run inside an sbatch job.
  p   = user params (strings)
  t   = profile["tools"][<tool>] block
  out = remote output directory for this step (already created by the sbatch preamble)
Every adapter also declares FILE_PARAMS: param names that hold input files/dirs. launch.py uploads
those from the local machine when they exist locally (remote absolute paths are left alone).

Commands were lifted from the working invocations in the older pipelines (pipeline_opt_v3 /
pipeline_bdark) and the BindCraft slurm scripts on the cluster. None of these adapters has been
run from this repo yet: status is "untested" until a smoke run passes.
"""
import json
import os
import posixpath
import shlex

q = shlex.quote


def _req(p, key, tool):
    if not p.get(key):
        raise SystemExit("[%s] missing required param: %s" % (tool, key))
    return p[key]


def _tpath(t, key, tool):
    """A profile path that must be filled in. Empty means the kit deliberately did not ship it,
    because it lives under another person's directory and would carry their NetID.

    Refusing matters more than it looks: an empty `env_path` would render as `/bin/python`, which
    exists on the cluster and is the WRONG interpreter, so the job would run and give nonsense.
    KeyError is deliberate: the console already turns it into "your profile has no X entry".
    """
    v = (t.get(key) or "").strip()
    if not v:
        raise KeyError("tools.%s.%s" % (tool, key))
    return v


def _rt(prof):
    return prof["runtime"]


# ------------------------------------------------------------------ backbone
def rfd1(p, t, out, prof):
    pdb, contigs = _req(p, "pdb", "rfd1"), _req(p, "contigs", "rfd1")
    args = [
        "hydra.run.dir=%s" % out,
        "inference.schedule_directory_path=%s" % out,
        "inference.output_prefix=%s/RFD" % out,
        "inference.model_directory_path=%s" % t["model_path"],
        "inference.input_pdb=%s" % pdb,
        "inference.num_designs=%s" % p.get("num_designs", 10),
        "contigmap.contigs=%s" % contigs,
    ]
    if p.get("hotspots"):
        args.append("ppi.hotspot_res=%s" % p["hotspots"])
    extra = p.get("extra", "")
    return (
        "source %s/bin/activate\n"
        "TF_FORCE_UNIFIED_MEMORY=1 XLA_PYTHON_CLIENT_MEM_FRACTION=4.0 OPENMM_CPU_THREADS=4 HYDRA_FULL_ERROR=1 \\\n"
        "python %s/scripts/run_inference.py %s %s\n"
    ) % (q(_rt(prof)["main_venv"]), q(t["install_path"]), " ".join(q(a) for a in args), extra)


rfd1.FILE_PARAMS = ["pdb"]


def rfd3(p, t, out, prof):
    spec = _req(p, "spec", "rfd3")
    venv = t["venv_path"]
    # A spec embeds an absolute path to its input PDB, which cannot be known before upload.
    # If `pdb` is given, point every entry at the uploaded copy.
    #
    # Into the run's own out/, never back over the spec it read (2026-11-23). A spec given as a
    # local path is uploaded first, so rewriting that copy was harmless and that is the only way the
    # brief ever produced one; a spec given as a CLUSTER path is not copied anywhere, and rewriting
    # it edits the file where it lies, which may be a shared one. `|| exit 1` for the same reason as
    # bindcraft below: there is no `set -e`, and the epilogue's `rc=$?` reads only the last command.
    repoint = ""
    if p.get("pdb"):
        spec_used = "%s/spec_used.json" % str(out).rstrip("/")
        repoint = (
            "%s/bin/python - <<'SPEC_EOF' || exit 1\n"
            "import json\n"
            "s = json.load(open(%r))\n"
            "for k in s: s[k]['input'] = %r\n"
            "json.dump(s, open(%r, 'w'), indent=2)\n"
            "print('spec ->', %r, 'with input ->', %r)\n"
            "SPEC_EOF\n"
        ) % (q(venv), spec, p["pdb"], spec_used, spec_used, p["pdb"])
        spec = spec_used
    step = p.get("step_scale", 3.0)
    gamma = p.get("gamma_0", 0.2)
    patch = (
        "%s/bin/python - <<'PATCH_EOF'\n"
        "import re, pathlib\n"
        "c = list(pathlib.Path(%r).rglob('rfd3/transforms/pipelines.py'))\n"
        "if c:\n"
        "    txt = c[0].read_text()\n"
        "    new = re.sub(r\"\"\"setdefault\\([\"']max_ppi_hotspots_frac_to_provide[\"'],\\s*0(?:\\.0+)?\\)\"\"\",\n"
        "                 'setdefault(\"max_ppi_hotspots_frac_to_provide\", 1.0)', txt)\n"
        "    if new != txt:\n"
        "        c[0].write_text(new); print('patched hotspot conditioning in', c[0])\n"
        "else:\n"
        "    print('WARNING: rfd3 pipelines.py not found; hotspots may be ignored')\n"
        "PATCH_EOF\n"
    ) % (q(venv), venv + "/lib")
    return repoint + patch + (
        "%s/bin/rfd3 design out_dir=%s ckpt_path=%s inputs=%s n_batches=%s diffusion_batch_size=1 "
        "inference_sampler.step_scale=%s inference_sampler.gamma_0=%s %s\n"
    ) % (q(venv), q(out), q(t["ckpt_path"]), q(spec), q(str(p.get("n_batches", 10))), q(str(step)),
         q(str(gamma)), p.get("extra", ""))


rfd3.FILE_PARAMS = ["spec", "pdb"]


def _conda(conda_sh, env):
    """Activate a conda env.

    `set +u` is required: conda's own activate.d hooks read unset variables
    (e.g. NVCC_PREPEND_FLAGS in the BindCraft env), which aborts under `set -u`.
    """
    return "set +u\nsource %s\nconda activate %s\nset -u\n" % (q(conda_sh), q(env))


def bindcraft(p, t, out, prof):
    settings, adv = _req(p, "settings", "bindcraft"), _req(p, "advanced", "bindcraft")
    filters = (" --filters %s" % q(p["filters"])) if p.get("filters") else ""
    # BindCraft reads the target from INSIDE the settings JSON, and an uploaded JSON is opaque:
    # nothing rewrote a path in it, so a local file (how every target starts, and what a fetch by
    # accession produces) named a path that does not exist on the cluster. `pdb` makes the target a
    # real parameter, uploaded like any other file, and `starting_pdb` is repointed at the uploaded
    # copy here, in the script you review. Same move as rfd3's spec `input` above.
    #
    # `|| exit 1` is not decoration: there is no `set -e`, and `rc=$?` in the epilogue reads only the
    # LAST command, so without it a failed rewrite would be followed by a full GPU run against the
    # path it failed to replace.
    #
    # It writes a NEW file into the run's own `out/` and runs that, never back over the input. A
    # settings file given as a local path is uploaded, so rewriting it in place would be harmless,
    # but one given as a cluster path usually lives in the shared install directory
    # (.../bindcraft/example/), and rewriting THAT edits another person's file for everybody. The
    # copy is also the honest record: the run directory holds the settings the job actually used.
    repoint, settings_used = "", settings
    if p.get("pdb"):
        settings_used = "%s/settings_used.json" % str(out).rstrip("/")
        repoint = (
            "python - <<'BC_TARGET_EOF' || exit 1\n"
            "import json\n"
            "s = json.load(open(%r))\n"
            "s['starting_pdb'] = %r\n"
            "json.dump(s, open(%r, 'w'), indent=4)\n"
            "print('settings ->', %r, 'with starting_pdb ->', %r)\n"
            "BC_TARGET_EOF\n"
        ) % (settings, p["pdb"], settings_used, settings_used, p["pdb"])
    # script: bindcraft.py (single target) or bindcraft_dual.py (the dual-target driver).
    return _conda(t["conda_sh"], t["conda_env"]) + repoint + (
        "cd %s\npython -u %s --settings %s --advanced %s%s\n"
    ) % (q(t["install_path"]), q(p.get("script", "bindcraft.py")), q(settings_used), q(adv), filters)


bindcraft.FILE_PARAMS = ["settings", "advanced", "filters", "pdb"]


def bindcraft2(p, t, out, prof):
    """BindCraft 2 via its own console script (bindcraft.cli:main) in its uv venv.

    Deliberately NOT `bash bindcraft.slurm`: that wrapper re-submits itself with sbatch, so calling
    it from inside a job would spawn further jobs. We are already in an allocation, so run the CLI.
    """
    # `config` is the campaign JSON and must go through the `design` subcommand
    # (`bindcraft design campaign.json`); `args` stays free-form for anything else.
    config_used = p.get("config")
    # The same opacity as bindcraft above, one level deeper: BC2's campaign JSON names its target
    # under `targets[].target_path`, a LIST. One uploaded file cannot say which entry it replaces,
    # so a config with two targets is REFUSED rather than having its first entry repointed: that
    # would run perfectly, against a target the person did not choose, with their uploaded file
    # ignored. Only `config` is rewritten; with a free-form `args` there is no JSON to rewrite.
    repoint = ""
    if p.get("pdb") and p.get("config"):
        # Into the run's own out/, never back over the input: the same rule as bindcraft above, and
        # here the input is as likely as not a campaign file the person keeps in their repo.
        config_used = "%s/campaign_used.json" % str(out).rstrip("/")
        repoint = (
            "%s/.venv/bin/python - <<'BC2_TARGET_EOF' || exit 1\n"
            "import json, sys\n"
            "c = json.load(open(%r))\n"
            "ts = c.get('targets') or []\n"
            "if len(ts) != 1:\n"
            "    sys.exit('this campaign names %%d targets, so one uploaded pdb cannot say which "
            "target_path to replace: write absolute cluster paths into the config instead'"
            " %% len(ts))\n"
            "ts[0]['target_path'] = %r\n"
            "json.dump(c, open(%r, 'w'), indent=2)\n"
            "print('campaign ->', %r, 'with target_path ->', %r)\n"
            "BC2_TARGET_EOF\n"
        ) % (t["install_path"], p["config"], p["pdb"], config_used, config_used, p["pdb"])
    args = p.get("args") or ("design " + q(config_used or _req(p, "config", "bindcraft2")))
    return repoint + (
        "export BINDCRAFT_AF2_PARAMS=%s\ncd %s\n%s/.venv/bin/bindcraft %s %s\n"
    ) % (q(t["weights_path"]), q(t["install_path"]), q(t["install_path"]), args, p.get("extra", ""))


bindcraft2.FILE_PARAMS = ["config", "pdb"]


# ------------------------------------------------------------------ sequence
def mpnn(p, t, out, prof):
    pdb, chains = _req(p, "pdb", "mpnn"), _req(p, "chains", "mpnn")
    flags = [
        "--pdb_path_chains", chains.replace(",", " "),
        "--out_folder", out + "/",
        "--num_seq_per_target", str(p.get("num_seqs", 8)),
        "--sampling_temp", str(p.get("temp", 0.2)),
        "--backbone_noise", str(p.get("backbone_noise", 0.1)),
        "--seed", str(p.get("seed", 37)),
        "--batch_size", "1",
    ]
    if str(p.get("soluble", "false")).lower() == "true":
        flags.append("--use_soluble_model")
    if p.get("fixed_positions_jsonl"):
        flags += ["--fixed_positions_jsonl", p["fixed_positions_jsonl"]]
    if p.get("bias_aa_jsonl"):
        flags += ["--bias_AA_jsonl", p["bias_aa_jsonl"]]
    if p.get("tied_positions_jsonl"):          # C2/homo-oligomer design: positions that must carry the same residue across chains
        flags += ["--tied_positions_jsonl", p["tied_positions_jsonl"]]
    if p.get("bias_by_res_jsonl"):             # per-position, per-amino-acid bias (L x 21 per chain)
        flags += ["--bias_by_res_jsonl", p["bias_by_res_jsonl"]]
    fl = " ".join(q(f) for f in flags)
    return (
        "source %s/bin/activate\nmkdir -p %s/seqs\n"
        "if [ -d %s ]; then FILES=$(ls %s/*.pdb); else FILES=%s; fi\n"
        "for f in $FILES; do\n"
        "  python %s/protein_mpnn_run.py --pdb_path \"$f\" %s %s || FAIL=1\n"
        "done\n"
    ) % (q(_rt(prof)["main_venv"]), q(out), q(pdb), q(pdb), q(pdb),
         q(t["install_path"]), fl, p.get("extra", ""))


mpnn.FILE_PARAMS = ["pdb", "fixed_positions_jsonl", "bias_aa_jsonl", "tied_positions_jsonl", "bias_by_res_jsonl"]


# ----------------------------------------------------------------- structure
_AF3_BINDS = (
    '  --bind "$D:/root/af_input" --bind "$OUTD:/root/af_output" --bind %(model)s:/root/models '
    "--bind %(db)s:/root/public_databases --bind \"$SCRATCH/af3_tmp:/tmp\""
)


def af3(p, t, out, prof):
    inputs = _req(p, "inputs", "af3")
    norun = " --norun_data_pipeline" if str(p.get("no_msa", "false")).lower() == "true" else ""
    programs = ('--bind %s:/root/AF3 ' % q(t["programs_path"])) if t.get("programs_path") else ""
    return (
        'IN=%(inputs)s\nmkdir -p "$SCRATCH/af3_tmp"\n'
        'for J in $(find "$IN" -name "*.json" | sort); do\n'
        '  D=$(dirname "$J"); N=$(basename "$D"); B=$(basename "$J" .json)\n'
        '  OUTD=%(out)s/$N; mkdir -p "$OUTD"\n'
        '  [ -f "$OUTD/.$B.done" ] && continue\n'
        '  singularity exec --nv %(programs)s\\\n'
        + _AF3_BINDS % dict(model=q(t["model_path"]), db=q(t["database_path"])) +
        ' \\\n  %(sif)s env XLA_FLAGS="--xla_disable_hlo_passes=custom-kernel-fusion-rewriter" \\\n'
        '  python /app/alphafold/run_alphafold.py --json_path="/root/af_input/$B.json" --model_dir=/root/models '
        '--db_dir=/root/public_databases --output_dir=/root/af_output --flash_attention_implementation=xla '
        '--num_diffusion_samples=%(ns)s%(norun)s >> "$OUTD/$B.log" 2>&1 && touch "$OUTD/.$B.done" || FAIL=1\n'
        'done\n'
    ) % dict(inputs=q(inputs), out=q(out), programs=programs, sif=q(t["container_path"]),
             ns=q(str(p.get("num_samples", 5))), norun=norun)


#: `target_pdb` is not read by this adapter at all (see chain.CHAIN_PARAMS): the chain's input
#: builder reads it. It is listed so a LOCAL second target is uploaded, to the same
#: `<run>/inputs/<basename>` that `chain._af3_inputs_prelude` names through
#: `core.remote_input_path`. A path already on the cluster does not exist locally, so it is left
#: exactly as given.
af3.FILE_PARAMS = ["inputs", "target_pdb"]


def alphafast(p, t, out, prof):
    inputs = _req(p, "inputs", "alphafast")
    skip_msa = str(p.get("no_msa", "false")).lower() == "true"
    msa_phase = (
        'for J in "$D"/*.json; do cp "$J" "$MSA/$(basename "${J%%.json}")_data.json"; done\n'
        if skip_msa else
        '  singularity exec --nv --bind "$D:/data/af_input:ro" --bind "$MSA:/data/af_msa_output" '
        '--bind %(db)s:/data/public_databases:ro --bind %(db)s/mmseqs:/data/mmseqs_databases:ro '
        '--bind "$SCRATCH/afast_tmp:/tmp" %(sif)s python /app/alphafold/run_data_pipeline.py '
        '--input_dir=/data/af_input --output_dir=/data/af_msa_output --db_dir=/data/public_databases '
        '--mmseqs_db_dir=/data/mmseqs_databases --temp_dir=/tmp >> "$OUTD/msa.log" 2>&1\n'
        # Without this guard a failed data pipeline leaves $MSA empty, inference is handed an empty
        # --input_dir, exits 0 having folded nothing, and the .done marker makes the skip permanent.
        '  if [ -z "$(ls -A "$MSA" 2>/dev/null)" ]; then echo "MSA FAILED for $N, see $OUTD/msa.log"; '
        'FAIL=1; continue; fi\n'
    )
    return (
        'IN=%(inputs)s\nmkdir -p "$SCRATCH/afast_tmp" "$SCRATCH/afast_jax"\n'
        'for D in $(find "$IN" -mindepth 1 -maxdepth 1 -type d | sort); do\n'
        '  N=$(basename "$D"); OUTD=%(out)s/$N; MSA="$OUTD/msa"; mkdir -p "$OUTD" "$MSA"\n'
        '  [ -f "$OUTD/.$N.done" ] && continue\n'
        + msa_phase +
        '  singularity exec --nv --bind "$MSA:/data/af_input:ro" --bind "$OUTD:/data/af_output" '
        '--bind %(model)s:/data/models:ro --bind "$SCRATCH/afast_jax:/data/jax_cache" %(sif)s '
        'python /app/alphafold/run_alphafold.py --input_dir=/data/af_input --model_dir=/data/models '
        '--output_dir=/data/af_output --force_output_dir --norun_data_pipeline '
        '--flash_attention_implementation=xla --num_diffusion_samples=%(ns)s '
        '--jax_compilation_cache_dir=/data/jax_cache >> "$OUTD/infer.log" 2>&1 && touch "$OUTD/.$N.done" || FAIL=1\n'
        'done\n'
    ) % dict(inputs=q(inputs), out=q(out), db=q(t["db_dir"]), sif=q(t["container_path"]),
             model=q(t["model_path"]), ns=q(str(p.get("num_samples", 5))))


alphafast.FILE_PARAMS = ["inputs", "target_pdb"]      # see the note on af3.FILE_PARAMS


def esmfold2(p, t, out, prof):
    inputs = _req(p, "inputs", "esmfold2")
    # Pin the model revision and stay offline: biohub/ESMFold2's `main` now ships a config written
    # by transformers 5.16.0.dev0 that the installed 4.57.6 fork cannot parse.
    rev = p.get("revision", t.get("revision", ""))
    extra = (" --revision %s" % q(rev)) if rev else ""
    esmc = p.get("esmc_path", t.get("esmc_path", ""))
    if esmc:
        extra += " --esmc-path %s" % q(esmc)
    if str(p.get("allow_download", "false")).lower() == "true":
        extra += " --allow-download"
    # HF_HUB_OFFLINE must be exported by the SHELL: huggingface_hub freezes it into a module
    # constant at import time, so setting it from Python inside the script is too late. Without it
    # the nested ESMC-6B load (which does not inherit local_files_only) goes online, re-resolves
    # `main` to the transformers-5.16 revision, and rewrites refs/main in the shared cache.
    offline = "" if str(p.get("allow_download", "false")).lower() == "true" else \
        "export HF_HUB_OFFLINE=1\nexport TRANSFORMERS_OFFLINE=1\nexport _PLAIN_SHELL_OFFLINE=1\n"
    return offline + (
        "export HF_HOME=%s\n"
        "%s/bin/python \"$PLAIN_REPO/scripts/fold_esmfold2.py\" --input-dir %s --output-dir %s "
        "--hf-cache-dir %s --designed-chains %s --num-loops %s --num-sampling-steps %s "
        "--num-diffusion-samples %s --seed %s%s\n"
    ) % (q(t["hf_cache_dir"]), q(t["venv_path"]), q(inputs), q(out), q(t["hf_cache_dir"]),
         q(str(p.get("designed_chains", "A"))), q(str(p.get("num_loops", 3))),
         q(str(p.get("num_sampling_steps", 50))), q(str(p.get("num_diffusion_samples", 1))),
         q(str(p.get("seed", 0))), extra)


esmfold2.FILE_PARAMS = ["inputs", "target_pdb"]      # see the note on af3.FILE_PARAMS

# --------------------------------------------- library-style tools (you write the script)
def _script_runner(python_bin, script, args, out, preamble=""):
    return (
        "%sexport OUT=%s\ncd %s\n%s %s %s\n"
    ) % (preamble, q(out), q(out), python_bin, q(script), args)


def mosaic(p, t, out, prof):
    script = _req(p, "script", "mosaic")
    # optional `data`: a local folder (target PDBs, ...) uploaded whole and exported as $DATA for the script / its args
    data = ("export DATA=%s\n" % q(p["data"])) if p.get("data") else ""
    return _script_runner(
        "%s/.venv/bin/python" % q(t["install_path"]), script, p.get("args", ""), out,
        preamble="export MOSAIC_HOME=%s\nexport BOLTZ_CACHE=%s\n%s" % (q(t["install_path"]), q(t["boltz_weights"]), data),
    )


mosaic.FILE_PARAMS = ["script", "data"]


def colabdesign(p, t, out, prof):
    script = _req(p, "script", "colabdesign")
    bc = prof["tools"]["bindcraft"]
    # By default use the colabdesign INSTALLED IN the BindCraft env. The shared source tree under
    # WieheLab is an old checkout that still calls np.int (removed in numpy 1.24), so putting it on
    # PYTHONPATH shadows the working copy and breaks the import. Opt in with source_tree=true only
    # if you specifically need that checkout.
    pre = ""
    if str(p.get("source_tree", "false")).lower() == "true":
        pre = "export PYTHONPATH=%s:${PYTHONPATH:-}\n" % q(t["install_path"])
    return _conda(bc["conda_sh"], bc["conda_env"]) + _script_runner(
        "python", script, p.get("args", ""), out, preamble=pre)


colabdesign.FILE_PARAMS = ["script"]


# ------------------------------------------------------------- boltz family
def boltz(p, t, out, prof):
    data = _req(p, "data", "boltz")
    flags = ["--out_dir", out, "--cache", t["cache_dir"],
             "--diffusion_samples", str(p.get("diffusion_samples", 1)),
             "--recycling_steps", str(p.get("recycling_steps", 3)),
             "--sampling_steps", str(p.get("sampling_steps", 200)),
             "--output_format", str(p.get("output_format", "mmcif")),
             # The mosaic venv ships torch 2.7.1+CPU, so boltz sees no GPU backend there.
             # Default stays "gpu" so a fixed/CUDA torch is used automatically once installed.
             "--accelerator", str(p.get("accelerator", "gpu"))]
    for key, flag in (("checkpoint", "--checkpoint"), ("step_scale", "--step_scale"), ("seed", "--seed")):
        if p.get(key):
            flags += [flag, str(p[key])]
    # boltz gets its own venv so its CUDA torch cannot disturb the NVIDIA stack JAX needs in
    # mosaic's venv. Falls back to mosaic's venv for profiles written before that split.
    venv = t.get("venv_path") or (t["install_path"] + "/.venv")
    return "%s/bin/boltz predict %s %s %s\n" % (
        q(venv), q(data), " ".join(q(f) for f in flags), p.get("extra", ""))


boltz.FILE_PARAMS = ["data", "checkpoint"]


def boltzgen(p, t, out, prof):
    # boltzgen needs a CUDA torch, so it lives in boltz_venv, not mosaic's venv (whose torch is a
    # CPU build: a design run there dies on "Torch not compiled with CUDA enabled").
    venv = t.get("venv_path") or (t["install_path"] + "/.venv")
    if p.get("spec"):
        # Structured form: `dir` (local folder, uploaded whole, so the target CIF and the scaffold
        # YAMLs that the spec references by RELATIVE path travel with it) + `spec` (YAML inside it).
        # mode=check runs `boltzgen check` (CPU-cheap, writes an annotated CIF: B-factor 80 marks binding residues).
        spec = (p["dir"].rstrip("/") + "/" + p["spec"]) if p.get("dir") else p["spec"]
        mode = p.get("mode", "run")
        if mode not in ("run", "check"):
            raise SystemExit("[boltzgen] mode must be run or check")
        if mode == "check":
            return "export OUT=%s\n%s/bin/boltzgen check %s --output %s %s\n" % (
                q(out), q(venv), q(spec), q(out + "/check"), p.get("extra", ""))
        flags = ["--output", q(out + "/bg"), "--protocol", q(p.get("protocol", "nanobody-anything")),
                 "--num_designs", q(str(p.get("num_designs", 100))), "--budget", q(str(p.get("budget", 20)))]
        if p.get("cache"):
            flags += ["--cache", q(p["cache"])]
        return "export OUT=%s\n%s/bin/boltzgen run %s %s %s\n" % (
            q(out), q(venv), q(spec), " ".join(flags), p.get("extra", ""))
    return "export OUT=%s\n%s/bin/boltzgen %s\n" % (
        q(out), q(venv), _req(p, "args", "boltzgen"))


boltzgen.FILE_PARAMS = ["dir"]


# ------------------------------------------------- CPU utilities from plain_bin
#: tool -> the executable name its job actually runs, from runs.local_bin_dir. The shared originals are
#: owned by someone else and have no execute bit, so `launch.py setup-bin` copies them into the user's own
#: space and chmods the COPIES. That makes the copy, not the original, the thing that decides whether these
#: tools work, which is why `api.profile_paths` checks it: health used to call seqkit `ok` from the readable
#: original while a job died with "No such file or directory" on the copy.
LOCAL_BIN_EXE = {"mmseqs2": "mmseqs", "cdhit": "cd-hit", "seqkit": "seqkit"}


def _local_bin(p, t, out, prof, exe, tool):
    """CPU utility from plain_bin. `args` is free-form and may reference $IN and $OUT."""
    return "export OUT=%s\nexport IN=%s\nexport PATH=%s:$PATH\ncd %s\n%s %s\n" % (
        q(out), q(p.get("infile", "")), q(prof["runs"]["local_bin_dir"]), q(out),
        q("%s/%s" % (prof["runs"]["local_bin_dir"], exe)), _req(p, "args", tool))


def mmseqs2(p, t, out, prof):
    return _local_bin(p, t, out, prof, LOCAL_BIN_EXE["mmseqs2"], "mmseqs2")


def cdhit(p, t, out, prof):
    return _local_bin(p, t, out, prof, LOCAL_BIN_EXE["cdhit"], "cdhit")


def seqkit(p, t, out, prof):
    return _local_bin(p, t, out, prof, LOCAL_BIN_EXE["seqkit"], "seqkit")


for _f in (mmseqs2, cdhit, seqkit):
    _f.FILE_PARAMS = ["infile"]

# --------------------------------------------------------- Proton-PottsMPNN (pH-state scoring)
def novelty(p, t, out, prof):
    """Approximate Adaptyv novelty level (1-4) for single-chain designs. Score the binder sequence, not a complex.

    Third-party code pinned by commit in the profile; runs from its own venv. HF is forced offline once the
    ESMFold v1 weights are cached (the install job downloads them), so a run never writes to a shared cache.
    """
    if not (p.get("csv") or p.get("fasta")):
        raise SystemExit("novelty needs csv=<name,sequence CSV> or fasta=<designs.fasta>")
    pre = ""
    src = p.get("csv")
    if p.get("fasta"):
        src = out + "/designs.csv"
        pre = "%s/bin/python \"$PLAIN_REPO/scripts/fasta_to_csv.py\" %s %s\n" % (q(t["venv_path"]), q(p["fasta"]), q(src))
    extra = " --skip-fold" if str(p.get("skip_fold", "false")).lower() == "true" else ""
    return (
        "unset PYTHONPATH PYTHONHOME\n"
        "export PATH=%s:$PATH\n"
        "export HF_HOME=%s\nexport NOVELTY_DB=%s\n"
        "export HF_HUB_OFFLINE=1\nexport TRANSFORMERS_OFFLINE=1\n"
        "%s"
        "%s/bin/python %s/novelty_scorer.py %s %s --db-dir %s --workdir %s --threads %s --cov-min %s%s\n"
    ) % (q(t["bin_dir"]), q(t["hf_cache_dir"]), q(t["db_dir"]), pre, q(t["venv_path"]), q(t["install_path"]),
         q(src), q(out + "/scores.csv"), q(t["db_dir"]), q(out + "/work"),
         q(str(p.get("threads", 8))), q(str(p.get("cov_min", 0.7))), extra)


novelty.FILE_PARAMS = ["csv", "fasta"]


def protonpotts(p, t, out, prof):
    """Score existing complexes under counterfactual protonation states (no design, no refold).

    HBPLUS_PATH is exported explicitly: the tool's own fallback is a hardcoded path on its author's
    laptop (upstream issue #1), so an unset variable must fail loudly, not silently misbehave.
    """
    indir = _req(p, "indir", "protonpotts")
    args = "--indir %s --out %s --ckpt %s --binder-chain %s --glob %s" % (
        q(indir), q(out), q(t["ckpt"]), q(p.get("binder_chain", "B")), q(p.get("glob", "*.cif")))
    if p.get("limit"):
        args += " --limit %s" % q(str(p["limit"]))
    for c in filter(None, p.get("controls", "").split(",")):
        args += " --control %s" % q(c)
    return (
        "export HBPLUS_PATH=%s\n"
        "%s/.venv/bin/python \"$PLAIN_REPO/scripts/protonpotts_eval.py\" %s\n"
    ) % (q(_tpath(t, "hbplus_path", "protonpotts")), q(t["install_path"]), args)


protonpotts.FILE_PARAMS = ["indir"]


def protonpotts_design(p, t, out, prof):
    """pH-switch redesign of existing complexes with the Potts block-descent engine (no validation)."""
    indir = _req(p, "indir", "protonpotts_design")
    args = "--indir %s --out %s --ckpt %s --binder-chain %s --lambdas %s --centers %s --seed %s" % (
        q(indir), q(out), q(t["ckpt"]), q(p.get("binder_chain", "B")), q(p.get("lambdas", "0.3,0.5,0.7,0.9")),
        q(p.get("centers", "HIS-P,HIS-P")), q(str(p.get("seed", 0))))
    if p.get("names"):
        args += " --names %s" % q(p["names"])
    return (
        "export HBPLUS_PATH=%s\n"
        "%s/.venv/bin/python \"$PLAIN_REPO/scripts/protonpotts_design.py\" %s\n"
    ) % (q(_tpath(t, "hbplus_path", "protonpotts_design")), q(t["install_path"]), args)


protonpotts_design.FILE_PARAMS = ["indir"]


# ------------------------------------------------------------------ RFD4-Proteina
def _rfd4_env(t):
    """Shell preamble shared by every rfd4 tool: pinned repo, offline weights, optional oracle."""
    lines = [
        "export PROJECT_ROOT=%s" % q(t["repo_path"]),
        "export DATA_PATH=%s" % q(t["data_path"]),
        "export HF_HOME=%s" % q(t["hf_home"]),
        # Weights were cached by maintenance/create_rfd4_env.sbatch at the revision pinned in
        # configs/inference.yaml. Offline keeps a run from touching that cache (the esmfold2 lesson).
        "export HF_HUB_OFFLINE=1",
        "export PATH=%s/bin:$PATH" % q(t["venv_path"]),
        "cd %s" % q(t["repo_path"]),
    ]
    for key, var in (("af3_image", "AF3_IMAGE"), ("af3_model_dir", "AF3_MODEL_DIR"),
                     ("af3_jax_cache_dir", "AF3_JAX_CACHE_DIR")):
        if t.get(key):
            lines.append("export %s=%s" % (var, q(t[key])))
    return "\n".join(lines) + "\n"


def _rfd4_inputs(p, t, out, tool):
    """Return (bash that prepares the input, value for `inputs=`).

    Either `inputs` (a ready spec / annotated CIF / directory) or `target` (a PDB/CIF from which the
    binder spec is written inside the job, so the structure path inside the spec is the uploaded one).
    """
    if p.get("target"):
        args = ["--target", q(p["target"]), "--chain", q(p.get("chain", "A")), "--out", q(out + "/spec.yaml"),
                "--binder-len", q(p.get("binder_len", "50-120")), "--name", q(p.get("name", "binder"))]
        for flag, key in (("--residues", "residues"), ("--target-contig", "target_contig"),
                          ("--hotspots", "hotspots"), ("--hotspot-atoms", "hotspot_atoms")):
            if p.get(key):
                args += [flag, q(p[key])]
        if str(p.get("no_seq", "false")).lower() == "true":
            args.append("--no-seq")
        if str(p.get("split_breaks", "false")).lower() == "true":
            args += ["--split-breaks", "--min-seg", q(str(p.get("min_seg", 10)))]
        prep = 'python "$PLAIN_REPO/scripts/rfd4_make_spec.py" %s || exit 1\ncat %s\n' % (
            " ".join(args), q(out + "/spec.yaml"))
        return prep, q(out + "/spec.yaml")
    # `inputs` may be a local DIRECTORY (uploaded whole, so a spec's relative `input:` CIFs travel with it);
    # `spec` then names the YAML inside it, e.g. inputs=pmhc/rfd4_vhh/armB spec=vhh_B.yaml
    base = _req(p, "inputs", tool)
    if p.get("spec"):
        base = base.rstrip("/") + "/" + p["spec"]
    return "", q(base)


def _rfd4_overrides(p, mode):
    ov = []
    if p.get("recycle"):
        ov.append("recycle_strategy=%s" % p["recycle"])
    elif mode == "inverse_folding":
        ov.append("recycle_strategy=medium/flat")
    elif p.get("task", "ppi") == "ppi":
        ov.append("recycle_strategy=medium/front_loaded")  # task table in docs/how-to/run-the-model.md
    if mode == "inverse_folding":
        ov.append("generation=inverse_folding")
        if p.get("tsr_k"):
            ov.append("generation.model.local_latents.simulation_step_params.tsr_k=%s" % p["tsr_k"])
    elif mode == "partial":
        if p.get("t_backbone") and p.get("t_latent"):
            ov += ["generation.args.partial_t_backbone=%s" % p["t_backbone"],
                   "generation.args.partial_t_latent=%s" % p["t_latent"]]
        else:
            ov.append("generation.args.partial_trajectory_fraction_steps=%s" % p.get("fraction", 0.3))
    if p.get("nsteps"):
        ov.append("generation.args.nsteps=%s" % p["nsteps"])
    if p.get("tsr_k_bb"):
        ov.append("generation.model.bb_ca.simulation_step_params.tsr_k=%s" % p["tsr_k_bb"])
    if p.get("seed"):
        ov.append("seed=%s" % p["seed"])
    if str(p.get("save_chain_of_interest", "false")).lower() == "true":
        ov.append("save_chain_of_interest=true")
    # The first run pays a torch.compile warm-up; skip it unless asked (smoke tests, short jobs).
    if str(p.get("compile", "false")).lower() != "true":
        ov.append("compile_lengths=null")
    tags = p.get("metrics")
    # Every override is shell-quoted by the caller, so write the plain token here: q("~metrics")
    # reproduces the previous literal '~metrics' exactly, and the tag list stops being a glob.
    ov.append("metrics_tags=[%s]" % tags if tags else "~metrics")
    return ov


def _rfd4_run(p, t, out, prof, tool, mode, search):
    prep, inputs = _rfd4_inputs(p, t, out, tool)
    ov = _rfd4_overrides(p, mode)
    cfg = ""
    if p.get("config"):
        d, _, f = str(p["config"]).rpartition("/")
        cfg = "--config-path %s --config-name %s " % (q(d), q(f.rsplit(".", 1)[0]))
    elif search:
        if not p.get("preset"):
            raise SystemExit("[rfd4_search] give preset=<inference_experiment> (e.g. inference_beam_example, "
                             "sm_binder_hbond_search) or config=<experiment yaml>")
        ov.insert(0, "inference_experiment=%s" % p["preset"])
    return _rfd4_env(t) + prep + (
        "rfd4-generate %sinputs=%s num_replicates=%s batch_size=%s out_dir=%s %s %s\n"
    ) % (cfg, inputs, q(str(p.get("num_replicates", 8))), q(str(p.get("batch_size", 8))), q(out + "/rfd4"),
         " ".join(q(o) for o in ov), p.get("extra", ""))


def rfd4(p, t, out, prof):
    """RFD4-Proteina generation. mode=generate (default) | partial | inverse_folding."""
    mode = p.get("mode", "generate")
    if mode not in ("generate", "partial", "inverse_folding"):
        raise SystemExit("[rfd4] mode must be generate, partial or inverse_folding")
    return _rfd4_run(p, t, out, prof, "rfd4", mode, search=False)


rfd4.FILE_PARAMS = ["inputs", "target", "config"]


def rfd4_search(p, t, out, prof):
    """Reward-guided (beam) search. Structure-only rewards need no oracle; oracle rewards need AF3_*."""
    return _rfd4_run(p, t, out, prof, "rfd4_search", "generate", search=True)


rfd4_search.FILE_PARAMS = ["inputs", "target", "config"]


def rfd4_evaluate(p, t, out, prof):
    """Score a folder of structures offline (rfd4-evaluate)."""
    tags = _req(p, "metrics", "rfd4_evaluate")
    return _rfd4_env(t) + (
        "rfd4-evaluate inputs=%s %s out_dir=%s %s\n"
    ) % (q(_req(p, "inputs", "rfd4_evaluate")), q("metrics_tags=[%s]" % tags), q(out + "/eval"),
         p.get("extra", ""))


rfd4_evaluate.FILE_PARAMS = ["inputs"]


def evopro(p, t, out, prof):
    """EvoPro genetic-algorithm binder optimisation, inside its own conda env (never the shared BindCraft one)."""
    wd = _req(p, "workdir", "evopro")
    cfg = p.get("config", "evopro.yaml")
    stack, af, lm = t["stack_dir"], t["alphafold_path"], t["ligandmpnn_path"]
    # The authors' example configs hard-code their own cluster. Specific paths first, generic last.
    rewrites = (
        ("/proj/kuhl_lab/alphafold/alphafold/data", af + "/alphafold/data"),
        ("/proj/kuhl_lab/alphafold/run/d", af + "/run"),
        ("/proj/kuhl_lab/alphafold", af),
        ("/proj/kuhl_lab/LigandMPNN", lm),
        ("/proj/kuhl_lab/evopro_public", t["evopro_path"]),
    )
    sed = "".join("sed -i 's#%s#%s#g' *.yaml *.flags\n" % (a, b) for a, b in rewrites)
    # AF2 reads <params_dir>/params/params_model_*.npz, but the weights are symlinked directly under
    # alphafold/alphafold/data/. A per-run dir makes <dir>/params point at them (nothing shared is written).
    sed += ("mkdir -p %s/af2data && ln -sfn %s/alphafold/data %s/af2data/params\n" % (q(out), q(af), q(out))
            + "sed -i 's#^--params_dir .*#--params_dir %s/af2data#' *.flags\n" % out)
    gen = "" if str(p.get("skip_json", "false")).lower() == "true" else \
        "python %s/evopro/run/generate_json.py @json.flags\n" % q(t["evopro_path"])
    return (
        _conda(t["conda_sh"], t["env_path"])
        # ligandmpnn is NOT on PYTHONPATH: its run.py is a regular module and would shadow the namespace
        # package alphafold/run/ ("from run.setup" then fails, 2026-11-11). evopro appends the tool
        # locations from the yaml itself.
        + "export PYTHONPATH=%s:%s/evopro:%s:%s/alphafold:${PYTHONPATH:-}\n" % (
            q(t["evopro_path"]), q(t["evopro_path"]), q(af), q(af))
        # the system libstdc++ is older than the one rdkit was built against; the env ships a newer one
        + "export LD_LIBRARY_PATH=%s/lib:${LD_LIBRARY_PATH:-}\n" % q(t["env_path"])
        + "mkdir -p %s/run && cp -r %s/. %s/run/ && cd %s/run\n" % (q(out), q(wd), q(out), q(out))
        + sed + gen
        + "python %s/evopro/run/run_evopro.py --config_file %s %s\n" % (
            q(t["evopro_path"]), q(cfg), p.get("extra", ""))
    )


evopro.FILE_PARAMS = ["workdir"]


# ------------------------------------------------------------------ LocalColabFold (OIT install)
def colabfold(p, t, out, prof):
    """LocalColabFold 1.5.5 from the Duke OIT install (module ColabFold/1.5.5), AF2 weights from BindCraft's params.

    msa_mode defaults to single_sequence (right for designed binders). Any mmseqs2_* mode sends the
    sequences to the public server api.colabfold.com, so it is refused unless allow_msa_server=true,
    the same rule the boltz adapter follows.
    """
    inputs = _req(p, "inputs", "colabfold")
    mode = str(p.get("msa_mode", "single_sequence"))
    if mode.startswith("mmseqs2") and str(p.get("allow_msa_server", "false")).lower() != "true":
        raise SystemExit("[colabfold] msa_mode=%s uploads the sequences to a public MSA server; "
                         "pass allow_msa_server=true only if you mean it (default is single_sequence)" % mode)
    data = out + "/cf_data"
    flags = ["--msa-mode", mode, "--model-type", str(p.get("model_type", "auto")),
             "--num-models", str(p.get("num_models", 5)), "--num-recycle", str(p.get("num_recycle", 3)),
             "--num-seeds", str(p.get("num_seeds", 1)), "--data", data]
    return (
        "export PATH=%s:$PATH\n"
        # weights: symlink the shared AF2 params into a per-run data dir (nothing is downloaded or written
        # in the shared install). ~/.cache stays out of it: the home quota is 25 GB.
        "export XDG_CACHE_HOME=\"$SCRATCH/xdg_cache\"\n"
        "mkdir -p %s/params\n"
        "for f in %s/params_model_*.npz; do ln -sfn \"$f\" %s/params/; done\n"
        # Marker names are the ones colabfold/download.py checks (read from the installed 1.5.5, 2026-11-11):
        # ptm -> download_finished.txt, multimer v3 -> download_complexes_multimer_v3_finished.txt. Only these two
        # families exist in BindCraft's params; multimer v1/v2 would still try to download.
        "touch %s/params/download_finished.txt %s/params/download_complexes_multimer_v3_finished.txt\n"
        "colabfold_batch %s %s %s %s\n"
    ) % (q(t["bin_dir"]), q(data), q(t["params_dir"]), q(data), q(data), q(data),
         " ".join(q(f) for f in flags), q(inputs), q(out + "/cf"), p.get("extra", ""))


colabfold.FILE_PARAMS = ["inputs"]


# ------------------------------------------------------------------ PyRosetta (library, colleague's env)
def rfaa(p, t, out, prof):
    """RoseTTAFold All-Atom (structure prediction; protein monomers/complexes, ligands, nucleic acids).

    Code, weights and sequence DBs are the lab's copy, used in place and read-only; the conda env is ours. Two ways in:
      fasta=<file>   one protein chain (chain A) through the repo's `protein` config
      config=<yaml>  your own hydra config (defaults: [base]; see the repo's rf2aa/config/inference/*.yaml). Files it
                     references must be absolute paths on the cluster, they are NOT uploaded.
    The MSA is built by make_msa.sh (hhblits on UniRef30/BFD, then hhsearch templates): minutes to an hour on CPU.
    make_msa.sh calls signalp6, which needs DTU's licence registered. By default a no-op stand-in is used, so the
    sequence is not trimmed of a signal peptide (fine for designed binders); signalp=real uses the env's own.
    """
    fasta, config = p.get("fasta"), p.get("config")
    if bool(fasta) == bool(config):
        raise SystemExit("[rfaa] give exactly one of fasta=<file> or config=<hydra yaml>")
    src, env = t["install_path"], t["env_path"]
    cpus, mem = str(p.get("num_cpus", 4)), str(p.get("mem_gb", 32))
    ov = ["checkpoint_path=" + src + "/RFAA_paper_weights.pt",
          "database_params.hhdb=" + src + "/pdb100_2021Mar03/pdb100_2021Mar03",
          "database_params.command=make_msa_wrap.sh",
          "database_params.num_cpus=" + cpus, "database_params.mem=" + mem,
          "output_path=" + out + "/rfaa", "loader_params.MAXCYCLE=" + str(p.get("max_cycle", 4))]
    if fasta:
        sel = ["--config-name", "protein"]
        ov += ["job_name=" + str(p.get("job_name", "rfaa")), "protein_inputs.A.fasta_file=" + fasta]
    else:
        sel = ["--config-dir", posixpath.dirname(config), "--config-name", posixpath.basename(config).rsplit(".", 1)[0]]
    shim = ""
    if str(p.get("signalp", "skip")) != "real":
        shim = (
            "mkdir -p %s/shim\n"
            "cat > %s/shim/signalp6 <<'SP_EOF'\n"
            "#!/bin/bash\n"
            "# stand-in for signalp6: an empty processed_entries.fasta means 'no signal peptide' to make_msa.sh\n"
            "while [ $# -gt 0 ]; do [ \"$1\" = \"--output_dir\" ] && d=\"$2\"; shift; done\n"
            "mkdir -p \"$d\"; : > \"$d/processed_entries.fasta\"\n"
            "SP_EOF\n"
            "chmod +x %s/shim/signalp6\n"
            "export PATH=%s/shim:$PATH\n") % (q(out), q(out), q(out), q(out))
    # rf2aa runs `./<database_params.command>` from the cwd, so an absolute path becomes ".//abs/path" and fails, and the
    # cwd must be writable (make_ss.sh drops files there) while the lab repo is not. A wrapper in the run dir calls the
    # real make_msa.sh by absolute path, which keeps its PIPE_DIR (and so the sequence DBs) pointing at the lab copy.
    # input_prep/make_ss.sh (PSIPRED) in the lab copy has no execute bit, so without this the secondary-structure step
    # fails with "Permission denied" while the run carries on without it. I do not chmod someone else's file: build
    # $OUT/pipe with symlinks to everything in the lab repo and OWN copies of make_msa.sh and input_prep/ that are
    # executable. make_msa.sh derives PIPE_DIR from its own location, so the DBs resolve through the symlinks.
    wrap = ("PIPE=%s/pipe\n"
            "mkdir -p \"$PIPE\"\n"
            "for f in %s/*; do b=$(basename \"$f\"); case \"$b\" in input_prep|make_msa.sh|outputs|examples) ;; "
            "*) ln -sfn \"$f\" \"$PIPE/$b\";; esac; done\n"
            "cp -r %s/input_prep \"$PIPE/\"; cp %s/make_msa.sh \"$PIPE/\"\n"
            "chmod +x \"$PIPE/input_prep/\"*.sh \"$PIPE/make_msa.sh\"\n"
            "cat > %s/make_msa_wrap.sh <<'MW_EOF'\n"
            "#!/bin/bash\n"
            "exec \"$(dirname \"$0\")/pipe/make_msa.sh\" \"$@\"\n"
            "MW_EOF\n"
            "chmod +x %s/make_msa_wrap.sh\n") % (q(out), src, src, src, q(out), q(out))
    return ("export PYTHONNOUSERSITE=1\n"
            "export CONDA_PREFIX=%s\n"          # make_ss.sh reads the psipred data from here
            "export PYTHONPATH=%s\n"
            "export PATH=%s/bin:$PATH\n"
            "%s%s"
            "cd %s\n"                           # make_ss.sh and hydra write into the cwd: it must be ours
            "%s/bin/python -m rf2aa.run_inference %s %s %s\n") % (
        q(env), q(src), q(env), shim, wrap, q(out), q(env), " ".join(q(x) for x in sel), " ".join(q(x) for x in ov),
        p.get("extra", ""))


rfaa.FILE_PARAMS = ["fasta", "config"]


def rfdesign(p, t, out, prof):
    """RFdesign (Wang et al. 2022): hallucination and inpainting with RoseTTAFold, from our own weights-complete copy.

    mode=hallucinate (hallucinate.py, scaffolds a motif or hallucinates a protein) or mode=inpaint (inpaint.py,
    fills in or resamples parts of a structure). The scripts load weights by relative path, so they run from
    inside the copy. torch 1.9 + cu111: Ampere only (a5000/a6000), never 5000_ada. Both flag styles follow the
    repo READMEs; anything else goes in `extra`.
    """
    mode = str(p.get("mode", "hallucinate"))
    if mode not in ("hallucinate", "inpaint"):
        raise SystemExit("[rfdesign] mode must be hallucinate or inpaint, got %r" % mode)
    pdb = _req(p, "pdb", "rfdesign")
    repo, env = t["repo_path"], t["env_path"]
    prefix = out + "/rfd/design"
    if mode == "hallucinate":
        if not (p.get("mask") or p.get("contigs")):
            raise SystemExit("[rfdesign] hallucinate needs mask=<spec> or contigs=<spec> (with len=)")
        flags = ["--pdb", pdb, "--out", prefix, "--num", str(p.get("num", 1)), "--steps", str(p.get("steps", "g600"))]
        for k in ("mask", "contigs", "len", "receptor", "exclude_aa", "force_aa"):
            if p.get(k):
                flags += ["--" + k, str(p[k])]
        script, sub = "hallucinate.py", "hallucination"
    else:
        if not p.get("contigs"):
            raise SystemExit("[rfdesign] inpaint needs contigs=<spec>, e.g. A25-50,10,A61-79")
        flags = ["--pdb", pdb, "--contigs", str(p["contigs"]), "--out", prefix]
        if p.get("num"):
            flags += ["--num_designs", str(p["num"])]
        script, sub = "inpaint.py", "inpainting"
    return ("export PYTHONNOUSERSITE=1\n"
            "export PYTHONPATH=%s\n"
            "mkdir -p %s\n"
            "cd %s/%s\n"
            "%s/bin/python %s %s %s\n") % (
        q(repo), q(out + "/rfd"), q(repo), sub, q(env), script, " ".join(q(f) for f in flags), p.get("extra", ""))


rfdesign.FILE_PARAMS = ["pdb", "receptor"]


def pyrosetta(p, t, out, prof):
    """Run a Python script with PyRosetta (2024.39, python 3.12) from the dhvi member's conda env.

    A LIBRARY, like mosaic and colabdesign: you write the script. $OUT is exported for it. The env is not
    ours (see the profile note), so health reports it as blocked or missing if it ever changes.
    """
    script = _req(p, "script", "pyrosetta")
    return _script_runner(
        "%s/bin/python" % q(_tpath(t, "env_path", "pyrosetta")), script, p.get("args", ""), out,
        preamble="unset PYTHONPATH PYTHONHOME\nexport PYTHONNOUSERSITE=1\n")


pyrosetta.FILE_PARAMS = ["script"]


def raygun(p, t, out, prof):
    """Raygun (Devkota et al., Nature 2026): template-based length/indel/substitution variants of ONE sequence.

    Sequence-only and not target-aware: the output FASTA is a candidate pool for make-inputs + AF3/ESMFold2,
    never a result by itself. The CLI keeps the first record of the template FASTA, so give it one binder.
    Samples are ranked by length-adjusted pseudo-log-likelihood and the top ones are written to
    <out>/raygun/filtered_<noise>_<n>.fasta (all raw samples and the .pll.tsv sit next to it).
    """
    fasta = _req(p, "fasta", "raygun")
    lo, hi = _req(p, "minlength", "raygun"), _req(p, "maxlength", "raygun")
    if int(lo) > int(hi):
        raise SystemExit("[raygun] minlength %s is larger than maxlength %s" % (lo, hi))
    flags = ["--minlength", str(lo), "--maxlength", str(hi),
             "--noiseratio", str(p.get("noise", "0.1")),
             "--num_raygun_samples_to_generate", str(p.get("num_samples", "50")),
             "--sample_ratio", str(p.get("sample_ratio", "10")),
             "--model", str(p.get("model", "8.8M")),
             "--numcycles", str(p.get("numcycles", "1"))]
    for opt in ("randomize_noise", "penalizerepeats"):
        if str(p.get(opt, "false")).lower() == "true":
            flags.append("--" + opt)
    return ("export PYTHONNOUSERSITE=1\n"
            "export TORCH_HOME=%s\n"
            "%s/bin/raygun-sample-single %s %s %s %s\n") % (
        q(t["torch_home"]), q(t["env_path"]), " ".join(q(f) for f in flags), p.get("extra", ""),
        q(fasta), q(out + "/raygun"))
raygun.FILE_PARAMS = ["fasta"]


def _raygun_precheck(p):
    """Raygun reduces every template to a fixed length of 50 and fails (a 20 TB allocation) below that."""
    f = p.get("fasta")
    if f and os.path.isfile(f):
        recs = [r for r in open(f).read().split(">") if r.strip()]
        n = len("".join(recs[0].splitlines()[1:]).strip()) if recs else 0
        if n < 50:
            raise SystemExit("[raygun] the template has %d residues; Raygun needs at least 50 (its fixed-length "
                             "representation). Use a longer template." % n)


raygun.PRECHECK = _raygun_precheck


# --------------------------------------------------------------------- filter
# A filter stage is a CPU job that runs one stdlib script out of this repo's own scripts/, which
# `launch.py push` puts on the cluster. Three consequences, all deliberate:
#
#  * no environment is activated and no module is loaded. These scripts import nothing but the
#    standard library precisely so that a filter can never be the stage that fails for want of a
#    venv, and so they run on any node the queue gives them;
#  * the interpreter is found rather than assumed. The lab venv is a convenience; a node's own
#    python3 runs them identically. This is the same three-line probe `plain/chain.py` uses for its
#    conversions, and it fails loudly instead of running `python` and getting python 2 or nothing;
#  * EVERY threshold is written into the command line, even when it equals the script's own default.
#    The rendered script is the audit trail: a gate you cannot see in the preview is a gate nobody
#    reviewed, and these are the stages whose numbers decide what survives.


def _filter_py(prof):
    """Bash that leaves a usable python in $PLAIN_PY, or stops the job saying so."""
    return ('PLAIN_PY=%s/bin/python\n'
            '[ -x "$PLAIN_PY" ] || PLAIN_PY=$(command -v python3 || command -v python)\n'
            '[ -n "$PLAIN_PY" ] || { echo "no python found to run the filter"; exit 1; }\n'
            'SCRIPT=$PLAIN_REPO/scripts/%%s\n'
            '[ -f "$SCRIPT" ] || { echo "$SCRIPT is not on the cluster: run launch.py push, then '
            'submit again"; exit 1; }\n') % q(_rt(prof)["main_venv"])


def _filter_cmd(prof, script, flags):
    return (_filter_py(prof) % script) + ('"$PLAIN_PY" "$SCRIPT" %s\n' % " ".join(q(f) for f in flags))


def filter_backbones(p, t, out, prof):
    flags = ["--in-dir", _req(p, "in_dir", "filter_backbones"), "--out-dir", out,
             "--cutoff", str(p.get("cutoff", 6.0)),
             "--min-hotspots", str(p.get("min_hotspots", 1)),
             "--target-chain", str(p.get("target_chain", "A")),
             "--binder-chain", str(p.get("binder_chain", "B")),
             "--max-keep", str(p.get("max_keep", 0))]
    if p.get("hotspots"):
        flags += ["--hotspots", str(p["hotspots"])]
    if p.get("target_span"):
        flags += ["--target-span", str(p["target_span"])]
    if p.get("anchors"):
        flags += ["--anchors", str(p["anchors"])]
    if str(p.get("fail_if_empty", "false")).lower() == "true":
        flags.append("--fail-if-empty")
    return _filter_cmd(prof, "filter_backbones.py", flags)


filter_backbones.FILE_PARAMS = ["in_dir"]


def filter_seqs(p, t, out, prof):
    flags = ["--in-dir", _req(p, "in_dir", "filter_seqs"), "--out-dir", out,
             "--best-per-backbone", str(p.get("best_per_backbone", 1)),
             "--max-aa-pct", str(p.get("max_aa_pct", 40.0)),
             "--aa", str(p.get("aa", "A")),
             "--min-len", str(p.get("min_len", 0)),
             "--max-len", str(p.get("max_len", 0)),
             "--max-total", str(p.get("max_total", 0))]
    if str(p.get("fail_if_empty", "false")).lower() == "true":
        flags.append("--fail-if-empty")
    return _filter_cmd(prof, "filter_seqs.py", flags)


filter_seqs.FILE_PARAMS = ["in_dir"]


def filter_structures(p, t, out, prof):
    flags = ["--in-dir", _req(p, "in_dir", "filter_structures"), "--out-dir", out,
             "--designed-chains", str(p.get("designed_chains", "B")),
             "--min-iptm", str(p.get("min_iptm", 0.0)),
             "--min-plddt", str(p.get("min_plddt", 0.0)),
             "--min-ptm", str(p.get("min_ptm", 0.0)),
             "--min-ranking", str(p.get("min_ranking", 0.0)),
             "--top-n", str(p.get("top_n", 0)),
             "--rank-by", str(p.get("rank_by", "iptm"))]
    if p.get("inputs_dir"):
        flags += ["--inputs-dir", str(p["inputs_dir"])]
    if str(p.get("no_clash", "false")).lower() == "true":
        flags.append("--no-clash")
    if str(p.get("fail_if_empty", "false")).lower() == "true":
        flags.append("--fail-if-empty")
    return _filter_cmd(prof, "filter_structures.py", flags)


filter_structures.FILE_PARAMS = ["in_dir", "inputs_dir"]


def combine_targets(p, t, out, prof):
    """`dirs` is "label=path label=path", which becomes one --dir per target.

    Split here rather than in the script so a missing second target is an adapter refusal with a
    name, before anything is queued, instead of an argparse error inside a job.
    """
    spec = str(_req(p, "dirs", "combine_targets")).split()
    pairs = [s for s in spec if "=" in s and s.split("=", 1)[0] and s.split("=", 1)[1]]
    if len(pairs) < 2:
        raise SystemExit("[combine_targets] an AND-gate needs at least two targets, as "
                         "`dirs=primary=/path/out secondary=/path2/out`; got %r" % (p.get("dirs"),))
    flags = ["--out-dir", out, "--designed-chains", str(p.get("designed_chains", "B")),
             "--metric", str(p.get("metric", "iptm")),
             "--min-weakest", str(p.get("min_weakest", 0.0)),
             "--top-n", str(p.get("top_n", 0))]
    for pair in pairs:
        flags += ["--dir", pair]
    if str(p.get("fail_if_empty", "false")).lower() == "true":
        flags.append("--fail-if-empty")
    return _filter_cmd(prof, "combine_targets.py", flags)


ADAPTERS = {f.__name__: f for f in
            (rfd1, rfd3, rfd4, rfd4_search, rfd4_evaluate, evopro, bindcraft, bindcraft2, mosaic, colabdesign, boltzgen,
             mpnn, af3, alphafast, esmfold2, boltz, protonpotts, protonpotts_design, novelty, mmseqs2, cdhit, seqkit,
             colabfold, pyrosetta, raygun, rfaa, rfdesign,
             filter_backbones, filter_seqs, filter_structures, combine_targets)}

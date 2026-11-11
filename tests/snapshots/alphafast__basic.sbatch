#!/bin/bash
#SBATCH --job-name=plain_alphafast
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=12:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_alphafast/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_alphafast
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_alphafast/out
echo "== plain step: alphafast  $(date)"

IN=/R/plain_runs/in/af3_in
mkdir -p "$SCRATCH/afast_tmp" "$SCRATCH/afast_jax"
for D in $(find "$IN" -mindepth 1 -maxdepth 1 -type d | sort); do
  N=$(basename "$D"); OUTD=/R/plain_runs/20000101_000000_alphafast/out/$N; MSA="$OUTD/msa"; mkdir -p "$OUTD" "$MSA"
  [ -f "$OUTD/.$N.done" ] && continue
  singularity exec --nv --bind "$D:/data/af_input:ro" --bind "$MSA:/data/af_msa_output" --bind /hpc/group/dhvi/AzoiteiLab/spa29/alphafast/databases:/data/public_databases:ro --bind /hpc/group/dhvi/AzoiteiLab/spa29/alphafast/databases/mmseqs:/data/mmseqs_databases:ro --bind "$SCRATCH/afast_tmp:/tmp" /hpc/group/dhvi/AzoiteiLab/spa29/alphafast/alphafast.sif python /app/alphafold/run_data_pipeline.py --input_dir=/data/af_input --output_dir=/data/af_msa_output --db_dir=/data/public_databases --mmseqs_db_dir=/data/mmseqs_databases --temp_dir=/tmp >> "$OUTD/msa.log" 2>&1
  if [ -z "$(ls -A "$MSA" 2>/dev/null)" ]; then echo "MSA FAILED for $N, see $OUTD/msa.log"; FAIL=1; continue; fi
  singularity exec --nv --bind "$MSA:/data/af_input:ro" --bind "$OUTD:/data/af_output" --bind /hpc/group/dhvi/WieheLab/MMH/setup/AF3_models:/data/models:ro --bind "$SCRATCH/afast_jax:/data/jax_cache" /hpc/group/dhvi/AzoiteiLab/spa29/alphafast/alphafast.sif python /app/alphafold/run_alphafold.py --input_dir=/data/af_input --model_dir=/data/models --output_dir=/data/af_output --force_output_dir --norun_data_pipeline --flash_attention_implementation=xla --num_diffusion_samples=5 --jax_compilation_cache_dir=/data/jax_cache >> "$OUTD/infer.log" 2>&1 && touch "$OUTD/.$N.done" || FAIL=1
done

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

#!/bin/bash
#SBATCH --job-name=plain_af3
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=08:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_af3/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_af3
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_af3/out
echo "== plain step: af3  $(date)"

IN=/R/plain_runs/in/af3_in
mkdir -p "$SCRATCH/af3_tmp"
for J in $(find "$IN" -name "*.json" | sort); do
  D=$(dirname "$J"); N=$(basename "$D"); B=$(basename "$J" .json)
  OUTD=/R/plain_runs/20000101_000000_af3/out/$N; mkdir -p "$OUTD"
  [ -f "$OUTD/.$B.done" ] && continue
  singularity exec --nv --bind /hpc/group/dhvi/WieheLab/MMH/setup/software/alphafold3:/root/AF3 \
  --bind "$D:/root/af_input" --bind "$OUTD:/root/af_output" --bind /hpc/group/dhvi/WieheLab/MMH/setup/AF3_models:/root/models --bind /opt/apps/community/alphafold3/AF3_databases:/root/public_databases --bind "$SCRATCH/af3_tmp:/tmp" \
  /hpc/group/dhvi/WieheLab/MMH/alphafold_v3.0.1/alphafold3.0.1_111125_latest.sif env XLA_FLAGS="--xla_disable_hlo_passes=custom-kernel-fusion-rewriter" \
  python /app/alphafold/run_alphafold.py --json_path="/root/af_input/$B.json" --model_dir=/root/models --db_dir=/root/public_databases --output_dir=/root/af_output --flash_attention_implementation=xla --num_diffusion_samples=3 --norun_data_pipeline >> "$OUTD/$B.log" 2>&1 && touch "$OUTD/.$B.done" || FAIL=1
done

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

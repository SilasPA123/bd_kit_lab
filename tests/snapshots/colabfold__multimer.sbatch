#!/bin/bash
#SBATCH --job-name=plain_colabfold
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=08:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_colabfold/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_colabfold
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_colabfold/out
echo "== plain step: colabfold  $(date)"

export PATH=/opt/apps/rhel9/localcolabfold-1.5.5/localcolabfold/colabfold-conda/bin:$PATH
export XDG_CACHE_HOME="$SCRATCH/xdg_cache"
mkdir -p /R/plain_runs/20000101_000000_colabfold/out/cf_data/params
for f in /opt/apps/rhel9/BindCraft-v.1.5.3/params/params_model_*.npz; do ln -sfn "$f" /R/plain_runs/20000101_000000_colabfold/out/cf_data/params/; done
touch /R/plain_runs/20000101_000000_colabfold/out/cf_data/params/download_finished.txt /R/plain_runs/20000101_000000_colabfold/out/cf_data/params/download_complexes_multimer_v3_finished.txt
colabfold_batch --msa-mode single_sequence --model-type alphafold2_multimer_v3 --num-models 2 --num-recycle 6 --num-seeds 3 --data /R/plain_runs/20000101_000000_colabfold/out/cf_data /R/plain_runs/in/complex.fasta /R/plain_runs/20000101_000000_colabfold/out/cf

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

#!/bin/bash
#SBATCH --job-name=plain_mosaic
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=08:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_mosaic/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_mosaic
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_mosaic/out
echo "== plain step: mosaic  $(date)"

export MOSAIC_HOME=/hpc/group/dhvi/AzoiteiLab/spa29/mosaic
export BOLTZ_CACHE=/hpc/group/dhvi/AzoiteiLab/spa29/boltz_weights
export DATA=/R/plain_runs/in/data
export OUT=/R/plain_runs/20000101_000000_mosaic/out
cd /R/plain_runs/20000101_000000_mosaic/out
/hpc/group/dhvi/AzoiteiLab/spa29/mosaic/.venv/bin/python /R/plain_runs/in/run.py

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

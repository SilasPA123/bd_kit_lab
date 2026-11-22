#!/bin/bash
#SBATCH --job-name=plain_boltz
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=06:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_boltz/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_boltz
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_boltz/out
echo "== plain step: boltz  $(date)"

/hpc/group/dhvi/AzoiteiLab/spa29/boltz_venv/bin/boltz predict /R/plain_runs/in/x.yaml --out_dir /R/plain_runs/20000101_000000_boltz/out --cache /hpc/group/dhvi/AzoiteiLab/spa29/boltz_weights --diffusion_samples 2 --recycling_steps 3 --sampling_steps 200 --output_format mmcif --accelerator gpu --seed 3

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

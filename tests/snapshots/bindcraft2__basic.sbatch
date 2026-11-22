#!/bin/bash
#SBATCH --job-name=plain_bindcraft2
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=16:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_bindcraft2/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_bindcraft2
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_bindcraft2/out
echo "== plain step: bindcraft2  $(date)"

export BINDCRAFT_AF2_PARAMS=/opt/apps/rhel9/BindCraft-v.1.5.3/params
cd /hpc/group/dhvi/AzoiteiLab/spa29/bindcraft2
/hpc/group/dhvi/AzoiteiLab/spa29/bindcraft2/.venv/bin/bindcraft design /R/plain_runs/in/c.json

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

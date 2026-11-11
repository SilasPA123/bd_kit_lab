#!/bin/bash
#SBATCH --job-name=plain_esmfold2
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=12:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_esmfold2/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_esmfold2
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_esmfold2/out
echo "== plain step: esmfold2  $(date)"

export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export _PLAIN_SHELL_OFFLINE=1
export HF_HOME=/hpc/group/dhvi/AzoiteiLab/spa29/esmfold2_cache
/hpc/group/dhvi/AzoiteiLab/spa29/esmfold2_venv/bin/python "$PLAIN_REPO/scripts/fold_esmfold2.py" --input-dir /R/plain_runs/in/af3_in --output-dir /R/plain_runs/20000101_000000_esmfold2/out --hf-cache-dir /hpc/group/dhvi/AzoiteiLab/spa29/esmfold2_cache --designed-chains B --num-loops 3 --num-sampling-steps 50 --num-diffusion-samples 1 --seed 0 --revision 8fc3ff471022fdce52c77030685eb775de0c00a3 --esmc-path /hpc/group/dhvi/AzoiteiLab/spa29/esmfold2_cache/hub/models--biohub--ESMC-6B/snapshots/45b0fa5d7fb06faefbd5e3b89bdcef35d564e79a

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

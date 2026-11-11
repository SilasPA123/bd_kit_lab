#!/bin/bash
#SBATCH --job-name=plain_raygun
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=12:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_raygun/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_raygun
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_raygun/out
echo "== plain step: raygun  $(date)"

export PYTHONNOUSERSITE=1
export TORCH_HOME=/hpc/group/dhvi/AzoiteiLab/spa29/raygun/torch_home
/hpc/group/dhvi/AzoiteiLab/spa29/raygun/env/bin/raygun-sample-single --minlength 50 --maxlength 50 --noiseratio 0.3 --num_raygun_samples_to_generate 20 --sample_ratio 5 --model 4.4M --numcycles 1 --randomize_noise --penalizerepeats  /R/plain_runs/in/binder.fasta /R/plain_runs/20000101_000000_raygun/out/raygun

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

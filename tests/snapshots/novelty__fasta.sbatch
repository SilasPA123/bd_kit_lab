#!/bin/bash
#SBATCH --job-name=plain_novelty
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=04:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_novelty/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_novelty
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_novelty/out
echo "== plain step: novelty  $(date)"

unset PYTHONPATH PYTHONHOME
export PATH=/hpc/group/dhvi/AzoiteiLab/spa29/novelty_bin:$PATH
export HF_HOME=/hpc/group/dhvi/AzoiteiLab/spa29/novelty_hf_cache
export NOVELTY_DB=/hpc/group/dhvi/AzoiteiLab/spa29/novelty_db
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
/hpc/group/dhvi/AzoiteiLab/spa29/novelty_venv/bin/python "$PLAIN_REPO/scripts/fasta_to_csv.py" /R/plain_runs/in/d.fasta /R/plain_runs/20000101_000000_novelty/out/designs.csv
/hpc/group/dhvi/AzoiteiLab/spa29/novelty_venv/bin/python /hpc/group/dhvi/AzoiteiLab/spa29/novelty_scorer/novelty_scorer.py /R/plain_runs/20000101_000000_novelty/out/designs.csv /R/plain_runs/20000101_000000_novelty/out/scores.csv --db-dir /hpc/group/dhvi/AzoiteiLab/spa29/novelty_db --workdir /R/plain_runs/20000101_000000_novelty/out/work --threads 8 --cov-min 0.7

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

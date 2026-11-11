#!/bin/bash
#SBATCH --job-name=plain_rfd4_search
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=12:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_rfd4_search/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_rfd4_search
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_rfd4_search/out
echo "== plain step: rfd4_search  $(date)"

export PROJECT_ROOT=/hpc/group/dhvi/AzoiteiLab/spa29/rfd4/RFD4-Proteina
export DATA_PATH=/hpc/group/dhvi/AzoiteiLab/spa29/rfd4/data_path
export HF_HOME=/hpc/group/dhvi/AzoiteiLab/spa29/rfd4/hf_home
export HF_HUB_OFFLINE=1
export PATH=/hpc/group/dhvi/AzoiteiLab/spa29/rfd4/RFD4-Proteina/.venv/bin:$PATH
cd /hpc/group/dhvi/AzoiteiLab/spa29/rfd4/RFD4-Proteina
python "$PLAIN_REPO/scripts/rfd4_make_spec.py" --target /R/plain_runs/in/t.pdb --chain A --out /R/plain_runs/20000101_000000_rfd4_search/out/spec.yaml --binder-len 50-120 --name binder || exit 1
cat /R/plain_runs/20000101_000000_rfd4_search/out/spec.yaml
rfd4-generate inputs=/R/plain_runs/20000101_000000_rfd4_search/out/spec.yaml num_replicates=8 batch_size=8 out_dir=/R/plain_runs/20000101_000000_rfd4_search/out/rfd4 inference_experiment=sm_binder_hbond_search recycle_strategy=medium/front_loaded compile_lengths=null '~metrics'

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

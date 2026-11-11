#!/bin/bash
#SBATCH --job-name=plain_colabdesign
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=12:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_colabdesign/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_colabdesign
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_colabdesign/out
echo "== plain step: colabdesign  $(date)"

set +u
source /opt/apps/rhel9/miniconda3-4/etc/profile.d/conda.sh
conda activate /opt/apps/rhel9/miniconda3-4/envs/BindCraft
set -u
export PYTHONPATH=/hpc/group/dhvi/WieheLab/MMH/setup/software/ColabDesign:${PYTHONPATH:-}
export OUT=/R/plain_runs/20000101_000000_colabdesign/out
cd /R/plain_runs/20000101_000000_colabdesign/out
python /R/plain_runs/in/run.py --x 1

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

#!/bin/bash
#SBATCH --job-name=plain_protonpotts_design
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=12:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_protonpotts_design/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_protonpotts_design
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_protonpotts_design/out
echo "== plain step: protonpotts_design  $(date)"

export HBPLUS_PATH=/hpc/group/dhvi/OTHERGROUP/bin/hbplus/hbplus
/hpc/group/dhvi/AzoiteiLab/spa29/ProtonPottsMPNN/.venv/bin/python "$PLAIN_REPO/scripts/protonpotts_design.py" --indir /R/plain_runs/in/cifs --out /R/plain_runs/20000101_000000_protonpotts_design/out --ckpt /hpc/group/dhvi/AzoiteiLab/spa29/ProtonPottsMPNN/checkpoints/potts_v6_afdb_edge_his0.3_acid0.06/epoch-0125.ckpt --binder-chain B --lambdas 0.3,0.5,0.7,0.9 --centers HIS-P,HIS-P --seed 0 --names n1,n2

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

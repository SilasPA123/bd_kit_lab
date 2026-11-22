#!/bin/bash
#SBATCH --job-name=plain_rfdesign
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=06:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_rfdesign/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_rfdesign
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_rfdesign/out
echo "== plain step: rfdesign  $(date)"

export PYTHONNOUSERSITE=1
export PYTHONPATH=/hpc/group/dhvi/AzoiteiLab/spa29/rfdesign/RFDesign
mkdir -p /R/plain_runs/20000101_000000_rfdesign/out/rfd
cd /hpc/group/dhvi/AzoiteiLab/spa29/rfdesign/RFDesign/hallucination
/hpc/group/dhvi/AzoiteiLab/spa29/rfdesign/SE3-nvidia/bin/python hallucinate.py --pdb /R/plain_runs/in/pd1.pdb --out /R/plain_runs/20000101_000000_rfdesign/out/rfd/design --num 2 --steps g20,m3 --mask 15,A119-140,15,A63-82,5 --receptor /R/plain_runs/in/pdl1.pdb --exclude_aa C

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

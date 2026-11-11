#!/bin/bash
#SBATCH --job-name=plain_pyrosetta
#SBATCH --partition=common
#SBATCH --mem=16G
#SBATCH --cpus-per-task=8
#SBATCH --time=04:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_pyrosetta/slurm_%j.log

set -u
FAIL=0
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_pyrosetta
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_pyrosetta/out
echo "== plain step: pyrosetta  $(date)"

unset PYTHONPATH PYTHONHOME
export PYTHONNOUSERSITE=1
export OUT=/R/plain_runs/20000101_000000_pyrosetta/out
cd /R/plain_runs/20000101_000000_pyrosetta/out
/hpc/group/dhvi/OTHERGROUP/miniconda3/envs/pyrosetta/bin/python /R/plain_runs/in/interface.py --chains A,B

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

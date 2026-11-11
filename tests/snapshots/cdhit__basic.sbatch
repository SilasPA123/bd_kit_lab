#!/bin/bash
#SBATCH --job-name=plain_cdhit
#SBATCH --partition=common
#SBATCH --mem=16G
#SBATCH --cpus-per-task=8
#SBATCH --time=04:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_cdhit/slurm_%j.log

set -u
FAIL=0
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_cdhit
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_cdhit/out
echo "== plain step: cdhit  $(date)"

export OUT=/R/plain_runs/20000101_000000_cdhit/out
export IN=/R/plain_runs/in/x.fa
export PATH=/hpc/group/dhvi/AzoiteiLab/spa29/plain_bin:$PATH
cd /R/plain_runs/20000101_000000_cdhit/out
/hpc/group/dhvi/AzoiteiLab/spa29/plain_bin/cd-hit -i $IN -o $OUT/c -c 0.9

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

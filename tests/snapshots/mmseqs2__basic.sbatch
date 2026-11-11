#!/bin/bash
#SBATCH --job-name=plain_mmseqs2
#SBATCH --partition=common
#SBATCH --mem=16G
#SBATCH --cpus-per-task=8
#SBATCH --time=04:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_mmseqs2/slurm_%j.log

set -u
FAIL=0
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_mmseqs2
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_mmseqs2/out
echo "== plain step: mmseqs2  $(date)"

export OUT=/R/plain_runs/20000101_000000_mmseqs2/out
export IN=/R/plain_runs/in/x.fa
export PATH=/hpc/group/dhvi/AzoiteiLab/spa29/plain_bin:$PATH
cd /R/plain_runs/20000101_000000_mmseqs2/out
/hpc/group/dhvi/AzoiteiLab/spa29/plain_bin/mmseqs easy-cluster $IN $OUT/clu tmp

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

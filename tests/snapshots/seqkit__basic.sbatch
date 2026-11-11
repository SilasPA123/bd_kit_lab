#!/bin/bash
#SBATCH --job-name=plain_seqkit
#SBATCH --partition=common
#SBATCH --mem=16G
#SBATCH --cpus-per-task=8
#SBATCH --time=04:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_seqkit/slurm_%j.log

set -u
FAIL=0
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_seqkit
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_seqkit/out
echo "== plain step: seqkit  $(date)"

export OUT=/R/plain_runs/20000101_000000_seqkit/out
export IN=/R/plain_runs/in/x.fa
export PATH=/hpc/group/dhvi/AzoiteiLab/spa29/plain_bin:$PATH
cd /R/plain_runs/20000101_000000_seqkit/out
/hpc/group/dhvi/AzoiteiLab/spa29/plain_bin/seqkit stats $IN

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

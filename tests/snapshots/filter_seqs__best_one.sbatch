#!/bin/bash
#SBATCH --job-name=plain_filter_seqs
#SBATCH --partition=common
#SBATCH --mem=16G
#SBATCH --cpus-per-task=8
#SBATCH --time=00:30:00
#SBATCH --output=/R/plain_runs/20000101_000000_filter_seqs/slurm_%j.log

set -u
FAIL=0
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_filter_seqs
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_filter_seqs/out
echo "== plain step: filter_seqs  $(date)"

PLAIN_PY=/hpc/group/dhvi/AzoiteiLab/spa29/protein_design_venv/bin/python
[ -x "$PLAIN_PY" ] || PLAIN_PY=$(command -v python3 || command -v python)
[ -n "$PLAIN_PY" ] || { echo "no python found to run the filter"; exit 1; }
SCRIPT=$PLAIN_REPO/scripts/filter_seqs.py
[ -f "$SCRIPT" ] || { echo "$SCRIPT is not on the cluster: run launch.py push, then submit again"; exit 1; }
"$PLAIN_PY" "$SCRIPT" --in-dir /R/plain_runs/in/seqs --out-dir /R/plain_runs/20000101_000000_filter_seqs/out --best-per-backbone 1 --max-aa-pct 40 --aa A --min-len 0 --max-len 0 --max-total 0

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

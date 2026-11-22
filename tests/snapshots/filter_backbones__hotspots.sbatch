#!/bin/bash
#SBATCH --job-name=plain_filter_backbones
#SBATCH --partition=common
#SBATCH --mem=16G
#SBATCH --cpus-per-task=8
#SBATCH --time=00:30:00
#SBATCH --output=/R/plain_runs/20000101_000000_filter_backbones/slurm_%j.log

set -u
FAIL=0
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_filter_backbones
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_filter_backbones/out
echo "== plain step: filter_backbones  $(date)"

PLAIN_PY=/hpc/group/dhvi/AzoiteiLab/spa29/protein_design_venv/bin/python
[ -x "$PLAIN_PY" ] || PLAIN_PY=$(command -v python3 || command -v python)
[ -n "$PLAIN_PY" ] || { echo "no python found to run the filter"; exit 1; }
SCRIPT=$PLAIN_REPO/scripts/filter_backbones.py
[ -f "$SCRIPT" ] || { echo "$SCRIPT is not on the cluster: run launch.py push, then submit again"; exit 1; }
"$PLAIN_PY" "$SCRIPT" --in-dir /R/plain_runs/in/bb --out-dir /R/plain_runs/20000101_000000_filter_backbones/out --cutoff 6.0 --min-hotspots 1 --target-chain A --binder-chain B --max-keep 0 --hotspots A384,A408

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

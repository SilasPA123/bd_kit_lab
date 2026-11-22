#!/bin/bash
#SBATCH --job-name=plain_combine_targets
#SBATCH --partition=common
#SBATCH --mem=16G
#SBATCH --cpus-per-task=8
#SBATCH --time=00:30:00
#SBATCH --output=/R/plain_runs/20000101_000000_combine_targets/slurm_%j.log

set -u
FAIL=0
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_combine_targets
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_combine_targets/out
echo "== plain step: combine_targets  $(date)"

PLAIN_PY=/hpc/group/dhvi/AzoiteiLab/spa29/protein_design_venv/bin/python
[ -x "$PLAIN_PY" ] || PLAIN_PY=$(command -v python3 || command -v python)
[ -n "$PLAIN_PY" ] || { echo "no python found to run the filter"; exit 1; }
SCRIPT=$PLAIN_REPO/scripts/combine_targets.py
[ -f "$SCRIPT" ] || { echo "$SCRIPT is not on the cluster: run launch.py push, then submit again"; exit 1; }
"$PLAIN_PY" "$SCRIPT" --out-dir /R/plain_runs/20000101_000000_combine_targets/out --designed-chains B --metric iptm --min-weakest 0.7 --top-n 0 --dir primary=/R/plain_runs/in/p/out --dir secondary=/R/plain_runs/in/s/out

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

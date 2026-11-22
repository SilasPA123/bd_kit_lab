#!/bin/bash
#SBATCH --job-name=plain_filter_structures
#SBATCH --partition=common
#SBATCH --mem=16G
#SBATCH --cpus-per-task=8
#SBATCH --time=00:30:00
#SBATCH --output=/R/plain_runs/20000101_000000_filter_structures/slurm_%j.log

set -u
FAIL=0
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_filter_structures
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_filter_structures/out
echo "== plain step: filter_structures  $(date)"

PLAIN_PY=/hpc/group/dhvi/AzoiteiLab/spa29/protein_design_venv/bin/python
[ -x "$PLAIN_PY" ] || PLAIN_PY=$(command -v python3 || command -v python)
[ -n "$PLAIN_PY" ] || { echo "no python found to run the filter"; exit 1; }
SCRIPT=$PLAIN_REPO/scripts/filter_structures.py
[ -f "$SCRIPT" ] || { echo "$SCRIPT is not on the cluster: run launch.py push, then submit again"; exit 1; }
"$PLAIN_PY" "$SCRIPT" --in-dir /R/plain_runs/in/pred --out-dir /R/plain_runs/20000101_000000_filter_structures/out --designed-chains B --min-iptm 0.7 --min-plddt 70 --min-ptm 0.0 --min-ranking 0.0 --top-n 25 --rank-by iptm --inputs-dir /R/plain_runs/in/af3_in

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

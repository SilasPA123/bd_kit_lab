#!/bin/bash
#SBATCH --job-name=plain_mpnn
#SBATCH --partition=common
#SBATCH --mem=16G
#SBATCH --cpus-per-task=8
#SBATCH --time=02:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_mpnn/slurm_%j.log

set -u
FAIL=0
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_mpnn
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_mpnn/out
echo "== plain step: mpnn  $(date)"

source /hpc/group/dhvi/AzoiteiLab/spa29/protein_design_venv/bin/activate
mkdir -p /R/plain_runs/20000101_000000_mpnn/out/seqs
if [ -d /R/plain_runs/in/b.pdb ]; then FILES=$(ls /R/plain_runs/in/b.pdb/*.pdb); else FILES=/R/plain_runs/in/b.pdb; fi
for f in $FILES; do
  python /hpc/group/dhvi/WieheLab/ProteinMPNN/protein_mpnn_run.py --pdb_path "$f" --pdb_path_chains 'A B' --out_folder /R/plain_runs/20000101_000000_mpnn/out/ --num_seq_per_target 4 --sampling_temp 0.1 --backbone_noise 0.1 --seed 37 --batch_size 1 --use_soluble_model --fixed_positions_jsonl /R/plain_runs/in/fixed.jsonl --bias_AA_jsonl /R/plain_runs/in/bias.jsonl  || FAIL=1
done

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

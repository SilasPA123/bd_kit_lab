#!/bin/bash
#SBATCH --job-name=plain_evopro
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=16:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_evopro/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_evopro
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_evopro/out
echo "== plain step: evopro  $(date)"

set +u
source /opt/apps/rhel9/miniconda3-4/etc/profile.d/conda.sh
conda activate /hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/env
set -u
export PYTHONPATH=/hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/evopro:/hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/evopro/evopro:/hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/alphafold:/hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/alphafold/alphafold:${PYTHONPATH:-}
export LD_LIBRARY_PATH=/hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/env/lib:${LD_LIBRARY_PATH:-}
mkdir -p /R/plain_runs/20000101_000000_evopro/out/run && cp -r /R/plain_runs/in/evopro_smoke/. /R/plain_runs/20000101_000000_evopro/out/run/ && cd /R/plain_runs/20000101_000000_evopro/out/run
sed -i 's#/proj/kuhl_lab/alphafold/alphafold/data#/hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/alphafold/alphafold/data#g' *.yaml *.flags
sed -i 's#/proj/kuhl_lab/alphafold/run/d#/hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/alphafold/run#g' *.yaml *.flags
sed -i 's#/proj/kuhl_lab/alphafold#/hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/alphafold#g' *.yaml *.flags
sed -i 's#/proj/kuhl_lab/LigandMPNN#/hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/ligandmpnn#g' *.yaml *.flags
sed -i 's#/proj/kuhl_lab/evopro_public#/hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/evopro#g' *.yaml *.flags
mkdir -p /R/plain_runs/20000101_000000_evopro/out/af2data && ln -sfn /hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/alphafold/alphafold/data /R/plain_runs/20000101_000000_evopro/out/af2data/params
sed -i 's#^--params_dir .*#--params_dir /R/plain_runs/20000101_000000_evopro/out/af2data#' *.flags
python /hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/evopro/evopro/run/generate_json.py @json.flags
python /hpc/group/dhvi/AzoiteiLab/spa29/evopro_stack/evopro/evopro/run/run_evopro.py --config_file evopro.yaml

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

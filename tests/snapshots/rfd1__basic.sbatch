#!/bin/bash
#SBATCH --job-name=plain_rfd1
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=12:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_rfd1/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_rfd1
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_rfd1/out
echo "== plain step: rfd1  $(date)"

source /hpc/group/dhvi/AzoiteiLab/spa29/protein_design_venv/bin/activate
TF_FORCE_UNIFIED_MEMORY=1 XLA_PYTHON_CLIENT_MEM_FRACTION=4.0 OPENMM_CPU_THREADS=4 HYDRA_FULL_ERROR=1 \
python /hpc/group/dhvi/AzoiteiLab/spa29/rfdiffusion_code/scripts/run_inference.py hydra.run.dir=/R/plain_runs/20000101_000000_rfd1/out inference.schedule_directory_path=/R/plain_runs/20000101_000000_rfd1/out inference.output_prefix=/R/plain_runs/20000101_000000_rfd1/out/RFD inference.model_directory_path=/hpc/group/dhvi/WieheLab/RFdiffusion/models inference.input_pdb=/R/plain_runs/in/t.pdb inference.num_designs=2 'contigmap.contigs=[A1-100/0 60-80]' 'ppi.hotspot_res=[A30,A35]'

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

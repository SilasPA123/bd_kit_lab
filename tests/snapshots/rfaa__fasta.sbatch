#!/bin/bash
#SBATCH --job-name=plain_rfaa
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=08:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_rfaa/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/PipelinePlain
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_rfaa
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_rfaa/out
echo "== plain step: rfaa  $(date)"

export PYTHONNOUSERSITE=1
export CONDA_PREFIX=/hpc/group/dhvi/AzoiteiLab/spa29/rfaa/env
export PYTHONPATH=/hpc/group/dhvi/WieheLab/programs/RoseTTAFold-All-Atom
export PATH=/hpc/group/dhvi/AzoiteiLab/spa29/rfaa/env/bin:$PATH
mkdir -p /R/plain_runs/20000101_000000_rfaa/out/shim
cat > /R/plain_runs/20000101_000000_rfaa/out/shim/signalp6 <<'SP_EOF'
#!/bin/bash
# stand-in for signalp6: an empty processed_entries.fasta means 'no signal peptide' to make_msa.sh
while [ $# -gt 0 ]; do [ "$1" = "--output_dir" ] && d="$2"; shift; done
mkdir -p "$d"; : > "$d/processed_entries.fasta"
SP_EOF
chmod +x /R/plain_runs/20000101_000000_rfaa/out/shim/signalp6
export PATH=/R/plain_runs/20000101_000000_rfaa/out/shim:$PATH
PIPE=/R/plain_runs/20000101_000000_rfaa/out/pipe
mkdir -p "$PIPE"
for f in /hpc/group/dhvi/WieheLab/programs/RoseTTAFold-All-Atom/*; do b=$(basename "$f"); case "$b" in input_prep|make_msa.sh|outputs|examples) ;; *) ln -sfn "$f" "$PIPE/$b";; esac; done
cp -r /hpc/group/dhvi/WieheLab/programs/RoseTTAFold-All-Atom/input_prep "$PIPE/"; cp /hpc/group/dhvi/WieheLab/programs/RoseTTAFold-All-Atom/make_msa.sh "$PIPE/"
chmod +x "$PIPE/input_prep/"*.sh "$PIPE/make_msa.sh"
cat > /R/plain_runs/20000101_000000_rfaa/out/make_msa_wrap.sh <<'MW_EOF'
#!/bin/bash
exec "$(dirname "$0")/pipe/make_msa.sh" "$@"
MW_EOF
chmod +x /R/plain_runs/20000101_000000_rfaa/out/make_msa_wrap.sh
cd /R/plain_runs/20000101_000000_rfaa/out
/hpc/group/dhvi/AzoiteiLab/spa29/rfaa/env/bin/python -m rf2aa.run_inference --config-name protein checkpoint_path=/hpc/group/dhvi/WieheLab/programs/RoseTTAFold-All-Atom/RFAA_paper_weights.pt database_params.hhdb=/hpc/group/dhvi/WieheLab/programs/RoseTTAFold-All-Atom/pdb100_2021Mar03/pdb100_2021Mar03 database_params.command=make_msa_wrap.sh database_params.num_cpus=8 database_params.mem=32 output_path=/R/plain_runs/20000101_000000_rfaa/out/rfaa loader_params.MAXCYCLE=10 job_name=b1 protein_inputs.A.fasta_file=/R/plain_runs/in/binder.fasta

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

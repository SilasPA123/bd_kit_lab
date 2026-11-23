#!/bin/bash
#SBATCH --job-name=plain_rfd3
#SBATCH --partition=dhvi-gpu
#SBATCH --gres=gpu:a6000:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=4
#SBATCH --time=06:00:00
#SBATCH --output=/R/plain_runs/20000101_000000_rfd3/slurm_%j.log

set -u
FAIL=0
module load CUDA/12.4 2>/dev/null || true
export PLAIN_REPO=/hpc/group/dhvi/AzoiteiLab/spa29/bd_kit_lab
export SCRATCH=/cwork/spa29/scratch/plain/20000101_000000_rfd3
mkdir -p "$SCRATCH" /R/plain_runs/20000101_000000_rfd3/out
echo "== plain step: rfd3  $(date)"

/hpc/group/dhvi/AzoiteiLab/spa29/rfd3_venv/bin/python - <<'SPEC_EOF' || exit 1
import json
s = json.load(open('/R/plain_runs/in/spec.json'))
for k in s: s[k]['input'] = '/R/plain_runs/in/t.pdb'
json.dump(s, open('/R/plain_runs/20000101_000000_rfd3/out/spec_used.json', 'w'), indent=2)
print('spec ->', '/R/plain_runs/20000101_000000_rfd3/out/spec_used.json', 'with input ->', '/R/plain_runs/in/t.pdb')
SPEC_EOF
/hpc/group/dhvi/AzoiteiLab/spa29/rfd3_venv/bin/python - <<'PATCH_EOF'
import re, pathlib
c = list(pathlib.Path('/hpc/group/dhvi/AzoiteiLab/spa29/rfd3_venv/lib').rglob('rfd3/transforms/pipelines.py'))
if c:
    txt = c[0].read_text()
    new = re.sub(r"""setdefault\(["']max_ppi_hotspots_frac_to_provide["'],\s*0(?:\.0+)?\)""",
                 'setdefault("max_ppi_hotspots_frac_to_provide", 1.0)', txt)
    if new != txt:
        c[0].write_text(new); print('patched hotspot conditioning in', c[0])
else:
    print('WARNING: rfd3 pipelines.py not found; hotspots may be ignored')
PATCH_EOF
/hpc/group/dhvi/AzoiteiLab/spa29/rfd3_venv/bin/rfd3 design out_dir=/R/plain_runs/20000101_000000_rfd3/out ckpt_path=/hpc/group/dhvi/AzoiteiLab/spa29/rfd3_ckpt/rfd3_latest.ckpt inputs=/R/plain_runs/20000101_000000_rfd3/out/spec_used.json n_batches=10 diffusion_batch_size=1 inference_sampler.step_scale=2.0 inference_sampler.gamma_0=0.4

rc=$?; [ "$FAIL" -ne 0 ] && rc=1
echo "== finished rc=$rc  $(date)"
exit $rc

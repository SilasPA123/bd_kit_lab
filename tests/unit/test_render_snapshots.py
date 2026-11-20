"""Golden-file test: the sbatch script rendered for every wired tool must not change by accident.

The scripts encode hard-won behavior (CRLF-safe submit, set +u around conda, offline and pinned model
caches, GPU/CPU blocks, quoting). A refactor, a review patch or a model-written cleanup can drop any of it
without a single Python test failing. This test makes that visible: every difference shows up as a diff.

    python -m unittest discover -s tests/unit -v                       # compare
    PLAIN_UPDATE_SNAPSHOTS=1 python -m unittest discover -s tests/unit # rewrite after an INTENDED change

Rendering is a pure function (no ssh), and it uses tests/snapshots/profile_frozen.json, not
cluster_profile.json, so editing a path in the real profile does not break this test. Review the diff of
tests/snapshots/*.sbatch like code before committing an update.
"""
import difflib
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SNAP = ROOT / "tests" / "snapshots"
sys.path.insert(0, str(ROOT))

from plain import core                                                  # noqa: E402
from plain.adapters import ADAPTERS                                     # noqa: E402

RUN_DIR = "/R/plain_runs/20000101_000000_%s"
IN = "/R/plain_runs/in"

# tool -> {case name: (params, slurm overrides or None)}. Several cases per tool cover the branches.
CASES = {
    "rfd1": {"basic": (dict(pdb=IN + "/t.pdb", contigs="[A1-100/0 60-80]", hotspots="[A30,A35]", num_designs="2"), None)},
    "rfd3": {"spec_only": (dict(spec=IN + "/spec.json", n_batches="2"), None),
             "repoint_pdb": (dict(spec=IN + "/spec.json", pdb=IN + "/t.pdb", step_scale="2.0", gamma_0="0.4"), None)},
    "rfd4": {"target": (dict(target=IN + "/t.pdb", chain="A", hotspots="A56,A115", binder_len="50-80",
                              num_replicates="2", batch_size="2"), None),
             "split_breaks": (dict(target=IN + "/t.pdb", residues="17-131", split_breaks="true"), None),
             "inputs_spec": (dict(inputs=IN + "/arm", spec="vhh.yaml", num_replicates="4"), None),
             "partial": (dict(inputs=IN + "/b.cif", mode="partial", fraction="0.3"), None),
             "inverse_folding": (dict(inputs=IN + "/b.cif", mode="inverse_folding", tsr_k="4"), None),
             "metrics_compile": (dict(target=IN + "/t.pdb", metrics="ppi_refolding", compile="true", seed="7"), None)},
    "filter_backbones": {"hotspots": (dict(in_dir=IN + "/bb", hotspots="A384,A408", cutoff="6.0",
                                           min_hotspots="1"), None),
                         "report_only": (dict(in_dir=IN + "/bb", max_keep="20"), None)},
    "filter_seqs": {"best_one": (dict(in_dir=IN + "/seqs", best_per_backbone="1", max_aa_pct="40"), None)},
    "filter_structures": {"gate": (dict(in_dir=IN + "/pred", inputs_dir=IN + "/af3_in", min_iptm="0.7",
                                        min_plddt="70", designed_chains="B", top_n="25"), None),
                          "clash": (dict(in_dir=IN + "/pred", no_clash="true", rank_by="plddt"), None)},
    "combine_targets": {"and_gate": (dict(dirs="primary=" + IN + "/p/out secondary=" + IN + "/s/out",
                                          min_weakest="0.7"), None)},
    "rfd4_search": {"preset": (dict(target=IN + "/t.pdb", preset="sm_binder_hbond_search"), None)},
    "rfd4_evaluate": {"basic": (dict(inputs=IN + "/designs", metrics="ppi_refolding,hotspot_conditioning"), None)},
    "evopro": {"basic": (dict(workdir=IN + "/evopro_smoke"), None),
               "skip_json": (dict(workdir=IN + "/evopro_smoke", skip_json="true", config="x.yaml"), None)},
    "bindcraft": {"basic": (dict(settings=IN + "/s.json", advanced=IN + "/a.json"), None),
                  "dual": (dict(settings=IN + "/s.json", advanced=IN + "/a.json", script="bindcraft_dual.py",
                                filters=IN + "/f.json"), None)},
    "bindcraft2": {"basic": (dict(config=IN + "/c.json"), None)},
    "mosaic": {"basic": (dict(script=IN + "/run.py", args="--n 2"), None),
               "with_data": (dict(script=IN + "/run.py", data=IN + "/data"), None)},
    "colabdesign": {"basic": (dict(script=IN + "/run.py"), None),
                    "source_tree": (dict(script=IN + "/run.py", source_tree="true", args="--x 1"), None)},
    "boltzgen": {"args": (dict(args="--help"), None),
                 "check": (dict(dir=IN + "/bg", spec="spec.yaml", mode="check"), None),
                 "run": (dict(dir=IN + "/bg", spec="spec.yaml", num_designs="10", budget="2", cache="/R/c"), None)},
    "mpnn": {"file": (dict(pdb=IN + "/b.pdb", chains="B"), None),
             "soluble_fixed": (dict(pdb=IN + "/b.pdb", chains="A,B", soluble="true", num_seqs="4", temp="0.1",
                                    fixed_positions_jsonl=IN + "/fixed.jsonl", bias_aa_jsonl=IN + "/bias.jsonl"), None)},
    "af3": {"basic": (dict(inputs=IN + "/af3_in"), None),
            "no_msa": (dict(inputs=IN + "/af3_in", no_msa="true", num_samples="3"), None)},
    "alphafast": {"basic": (dict(inputs=IN + "/af3_in"), None),
                  "no_msa": (dict(inputs=IN + "/af3_in", no_msa="true"), {"gres": "gpu:a5000:1", "time": "02:00:00"})},
    "esmfold2": {"pinned_offline": (dict(inputs=IN + "/af3_in", designed_chains="B"), None),
                 "allow_download": (dict(inputs=IN + "/af3_in", allow_download="true"), None)},
    "boltz": {"basic": (dict(data=IN + "/x.yaml", diffusion_samples="2", seed="3"), None)},
    "colabfold": {"single_sequence": (dict(inputs=IN + "/binders.fasta"), None),
                  "multimer": (dict(inputs=IN + "/complex.fasta", model_type="alphafold2_multimer_v3", num_models="2",
                                    num_seeds="3", num_recycle="6"), None)},
    "raygun": {"basic": (dict(fasta=IN + "/binder.fasta", minlength="60", maxlength="80"), None),
               "options": (dict(fasta=IN + "/binder.fasta", minlength="50", maxlength="50", noise="0.3", num_samples="20",
                                sample_ratio="5", model="4.4M", randomize_noise="true", penalizerepeats="true"), None)},
    "rfdesign": {"hallucinate": (dict(pdb=IN + "/pd1.pdb", mask="15,A119-140,15,A63-82,5", num="2", steps="g20,m3",
                                      receptor=IN + "/pdl1.pdb", exclude_aa="C"), None),
                 "inpaint": (dict(mode="inpaint", pdb=IN + "/2KL8.pdb", contigs="A25-50,10,A61-79", num="4"), None)},
    "rfaa": {"fasta": (dict(fasta=IN + "/binder.fasta", job_name="b1", max_cycle="10", num_cpus="8"), None),
             "config": (dict(config=IN + "/complex.yaml", signalp="real"), None)},
    "pyrosetta": {"basic": (dict(script=IN + "/interface.py", args="--chains A,B"), None)},
    "protonpotts": {"basic": (dict(indir=IN + "/cifs", controls="a,b", limit="5"), None)},
    "protonpotts_design": {"basic": (dict(indir=IN + "/cifs", names="n1,n2"), None)},
    "novelty": {"fasta": (dict(fasta=IN + "/d.fasta"), None),
                "csv_skip_fold": (dict(csv=IN + "/d.csv", skip_fold="true", threads="4"), None)},
    "mmseqs2": {"basic": (dict(args="easy-cluster $IN $OUT/clu tmp", infile=IN + "/x.fa"), None)},
    "cdhit": {"basic": (dict(args="-i $IN -o $OUT/c -c 0.9", infile=IN + "/x.fa"), None)},
    "seqkit": {"basic": (dict(args="stats $IN", infile=IN + "/x.fa"), None)},
}


def _render(tool, params, overrides):
    prof = json.loads((SNAP / "profile_frozen.json").read_text())
    return core.render_sbatch(tool, dict(params), prof, RUN_DIR % tool, dict(overrides) if overrides else None)


def _all_cases():
    return [(t, n, p, o) for t, cases in sorted(CASES.items()) for n, (p, o) in sorted(cases.items())]


class SnapshotTests(unittest.TestCase):
    def test_every_adapter_has_a_case(self):
        missing = sorted(set(ADAPTERS) - set(CASES))
        self.assertFalse(missing, "add snapshot cases for new tools: %s" % missing)

    def test_no_case_for_unknown_tool(self):
        self.assertFalse(sorted(set(CASES) - set(ADAPTERS)))

    def test_rendering_is_deterministic(self):
        for tool, name, params, ov in _all_cases():
            self.assertEqual(_render(tool, params, ov), _render(tool, params, ov), "%s/%s" % (tool, name))

    def test_snapshots(self):
        update = os.environ.get("PLAIN_UPDATE_SNAPSHOTS") == "1"
        bad = []
        for tool, name, params, ov in _all_cases():
            got = _render(tool, params, ov)
            self.assertNotIn("\r", got, "%s/%s has a carriage return (sbatch rejects DOS line breaks)" % (tool, name))
            path = SNAP / ("%s__%s.sbatch" % (tool, name))
            if update:
                path.write_text(got, encoding="utf-8", newline="\n")
                continue
            if not path.exists():
                bad.append("%s: no snapshot (run with PLAIN_UPDATE_SNAPSHOTS=1)" % path.name)
                continue
            want = path.read_text(encoding="utf-8")
            if got != want:
                diff = "".join(difflib.unified_diff(want.splitlines(True), got.splitlines(True),
                                                    "snapshot/" + path.name, "rendered/" + path.name, n=2))
                bad.append(diff)
        if bad:
            self.fail("\n" + "\n".join(bad))


if __name__ == "__main__":
    unittest.main()

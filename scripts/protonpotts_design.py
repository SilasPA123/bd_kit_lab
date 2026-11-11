#!/usr/bin/env python3
"""Proton-PottsMPNN pH-switch REDESIGN of existing binder backbones (runs ON the cluster, in its venv).

For each complex structure in --indir (binder chain fixed by --binder-chain, every other chain is the
target and is never mutated) it runs the authors' Potts-head block-descent engine once per
combined_lambda in --lambdas (0 = pure stability, 1 = pure selectivity) and pins --centers
protonated residues (default two HIS-P: the EGFR objective is binding at pH 6.5 and not at 7.4, which
only histidine can deliver in that window).

Outputs in --out:
  designs.tsv         one row per design: parent, lambda, centres, energies, canonical sequence, token sequence
  designs.fasta       parent-labelled canonical sequences (feeds make-inputs / AF3 / AlphaFast)
  errors.txt          per-parent failures (never fatal)
Designs are NOT validated here: fold them (AF3 with the cached target MSA) before believing any of them.
"""
import argparse
import csv
import os
import sys
import traceback
from dataclasses import replace
from pathlib import Path

os.environ.pop("DEBUG", None)

from biotite.structure.io import load_structure

from mpnn.inference_engines.potts_mpnn_ph import PottsMPNNPHEngine, PHDesignCriteria


def criteria(lam, centers, k, max_mut):
    dep = {"HIS-P": ["HIS-S"], "ASP-P": ["ASP-D"], "GLU-P": ["GLU-D"]}
    return PHDesignCriteria(
        method="block_descent", backend="potts", temperature=0.05, samples_per_site=2,
        block_size=3, combined_lambda=lam, seed_source="native",
        center_types=centers, dep_map=dep,
        forbidden_tokens=["HIS-A", "ASP-A", "GLU-A", "UNK"],
        placement_by="scan_potts", placement_region=["all"],
        repetitive_window_parents=["ARG", "LYS", "HIS", "ASP", "GLU"],
        repetitive_window_radius=2, repetitive_window_weight=1.0,
        neighbour_k=k, max_mutations=max_mut, record_trajectory=False,
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--indir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--binder-chain", default="B")
    ap.add_argument("--names", default="", help="comma list of structure stems; default all *.cif")
    ap.add_argument("--lambdas", default="0.3,0.5,0.7,0.9")
    ap.add_argument("--centers", default="HIS-P,HIS-P")
    ap.add_argument("--neighbour-k", type=int, default=16)
    ap.add_argument("--max-mutations", type=int, default=20)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()

    if not os.environ.get("HBPLUS_PATH"):
        sys.exit("HBPLUS_PATH is unset; refusing to fall back to the author's laptop path")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    engine = PottsMPNNPHEngine(checkpoint_path=a.ckpt, extended_vocab="v6", out_directory=None,
                               write_fasta=False, write_structures=False)
    print("device:", engine.device, flush=True)
    lams = [float(x) for x in a.lambdas.split(",")]
    centers = a.centers.split(",")
    crits = [criteria(l, centers, a.neighbour_k, a.max_mutations) for l in lams]

    names = [n for n in a.names.split(",") if n]
    paths = [Path(a.indir) / (n + ".cif") for n in names] if names else sorted(Path(a.indir).glob("*.cif"))
    rows, errs = [], []
    for i, path in enumerate(paths, 1):
        try:
            aa = load_structure(str(path), model=1)
            dset = engine.run_ph_redesign(atom_array=aa, binder_chain=a.binder_chain,
                                          criteria_list=crits, seed=a.seed)
            for j, d in enumerate(dset):
                rows.append(dict(
                    parent=path.stem, design=j, combined_lambda=d.combined_lambda,
                    n_centers=d.n_centers,
                    centers=";".join("%s:%s" % (r, t) for r, t in zip(d.center_res_ids or [],
                                                                      d.center_protonation_types or [])),
                    potts_energy=d.final_potts_energy, selective_energy=d.selective_energy,
                    canonical_sequence=d.canonical_sequence,
                    extended_tokens=" ".join(d.extended_tokens)))
            print("[%d/%d] %s -> %d designs" % (i, len(paths), path.stem, len(dset)), flush=True)
        except Exception as e:  # noqa: BLE001  one bad parent must not kill the batch
            errs.append("%s: %s" % (path.stem, e))
            print("[%d/%d] %s FAILED: %s" % (i, len(paths), path.stem, e), flush=True)
            traceback.print_exc()
    if rows:
        with open(out / "designs.tsv", "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]), delimiter="\t")
            w.writeheader()
            w.writerows(rows)
        seen = set()
        with open(out / "designs.fasta", "w") as fh:
            for r in rows:
                key = (r["parent"], r["canonical_sequence"])
                if key in seen:
                    continue
                seen.add(key)
                fh.write(">%s_pp%d lambda=%s centers=%s\n%s\n" % (
                    r["parent"], r["design"], r["combined_lambda"], r["centers"], r["canonical_sequence"]))
    (out / "errors.txt").write_text("\n".join(errs))
    print("done: %d designs from %d parents, %d failed parents" % (len(rows), len(paths), len(errs)), flush=True)
    sys.exit(0 if rows else 1)


if __name__ == "__main__":
    main()

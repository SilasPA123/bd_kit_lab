#!/usr/bin/env python3
"""Score existing binder-target complexes with Proton-PottsMPNN (runs ON the cluster, in its venv).

For every structure in --indir it reports, for the binder chain only:
  * the native protonation tokens the model's FLAML labeller assigns (HIS-S/-P, ASP-D/-P, GLU-D/-P)
  * g_bind (Potts proxy, model units, more negative = stronger) under counterfactual protonation states,
    with the backbone FIXED (no refold):  neutral  = His HIS-S, Asp/Glu deprotonated (-D, -D)
                                          acidic   = every binder His HIS-P
  * the same for each titratable residue alone (single-site flips from the neutral base)

Sign convention: d_* = g_bind(protonated) - g_bind(neutral). NEGATIVE = the protonated state binds
better, i.e. "binds when acidic, weaker at neutral pH" (the EGFR objective: bind at 6.5, not at 7.4).
Units are model-internal and size dependent: compare against controls, never read them as kcal/mol.

Outputs: <out>/protonpotts_designs.csv (one row per structure), <out>/protonpotts_sites.csv (one row per
titratable binder residue). Per-structure errors are logged and skipped, never fatal.
"""
import argparse
import csv
import json
import os
import sys
import traceback
from pathlib import Path

os.environ.pop("DEBUG", None)  # a stray non-boolean DEBUG breaks environs/foundry

import numpy as np
import torch
from atomworks.ml.utils.token import get_token_starts

from mpnn.inference_engines.potts_mpnn_ph import PottsMPNNPHEngine
from mpnn.potts_inference import prepare_potts_input

NEUTRAL = {"HIS": "HIS-S", "ASP": "ASP-D", "GLU": "GLU-D"}
PROTONATED = {"HIS": "HIS-P", "ASP": "ASP-P", "GLU": "GLU-P"}
CONTACT_A = 4.5


def binder_view(aa, binder_chain, idx_to_tok, S):
    """Binder token positions in ascending res_id, with native token names and residue ids."""
    taa = aa[get_token_starts(aa)]
    pos = sorted((p for p, c in enumerate(taa.chain_id) if str(c) == binder_chain),
                 key=lambda p: int(taa.res_id[p]))
    return taa, pos, [idx_to_tok[int(S[p])] for p in pos], [int(taa.res_id[p]) for p in pos]


def interface_res_ids(aa, binder_chain):
    """res_ids of binder residues with any heavy atom within CONTACT_A of the target."""
    chain = np.array([str(c) for c in aa.chain_id])
    heavy = np.array([str(e) != "H" for e in aa.element])
    b = (chain == binder_chain) & heavy
    t = (chain != binder_chain) & heavy
    bx, tx = aa.coord[b], aa.coord[t]
    d = np.linalg.norm(bx[:, None, :] - tx[None, :, :], axis=-1).min(axis=1)
    rid = np.asarray(aa.res_id)[b]
    return {int(r) for r, dd in zip(rid, d) if dd <= CONTACT_A}


def native_labels(taa, chain_sel, idx_to_tok, S, binder_chain=None):
    out = []
    for p, (c, r) in enumerate(zip(taa.chain_id, taa.res_id)):
        tok = idx_to_tok[int(S[p])]
        if tok.split("-")[0] in NEUTRAL and chain_sel(str(c)):
            out.append("%s%d:%s" % (str(c), int(r), tok))
    return ";".join(out)


def score_one(engine, path, binder_chain, idx_to_tok):
    prep = prepare_potts_input(str(path), extended_vocab="v6")
    aa = prep["atom_array"]
    S = prep["network_input"]["input_features"]["S"][0].cpu()
    taa, pos, native, rids = binder_view(aa, binder_chain, idx_to_tok, S)
    if not pos:
        raise ValueError("no residues on binder chain %r" % binder_chain)
    iface = interface_res_ids(aa, binder_chain)
    resname = [t.split("-")[0] for t in native]
    his = [i for i, r in enumerate(resname) if r == "HIS"]
    acid = [i for i, r in enumerate(resname) if r in ("ASP", "GLU")]

    neutral = list(native)
    for i in his + acid:
        neutral[i] = NEUTRAL[resname[i]]
    all_hp = list(neutral)
    for i in his:
        all_hp[i] = PROTONATED["HIS"]
    sets = [None, neutral, all_hp]
    site_idx = his + acid
    for i in site_idx:
        s = list(neutral)
        s[i] = PROTONATED[resname[i]]
        sets.append(s)

    res = engine.compute_g_bind_batch(str(path), binder_chain=binder_chain, binder_token_sets=sets)
    g = [r["g_bind"] for r in res]
    g_native, g_neutral, g_hp = g[0], g[1], g[2]
    site_rows = []
    for k, i in enumerate(site_idx):
        site_rows.append(dict(
            residue="%s%d" % (resname[i], rids[i]), res_id=rids[i], kind=resname[i],
            interface=int(rids[i] in iface), native_token=native[i],
            d_protonated=g[3 + k] - g_neutral))
    his_sites = [s for s in site_rows if s["kind"] == "HIS"]
    iface_his = [s for s in his_sites if s["interface"]]
    best = min(iface_his, key=lambda s: s["d_protonated"]) if iface_his else None
    row = dict(
        n_binder=len(pos), n_his=len(his), n_his_interface=len(iface_his),
        n_acid=len(acid), n_acid_interface=sum(1 for i in acid if rids[i] in iface),
        native_his_p=sum(1 for t in native if t == "HIS-P"),
        native_acid_p=sum(1 for t in native if t in ("ASP-P", "GLU-P")),
        native_binder_states=";".join("%s%d:%s" % (t.split("-")[0], r, t)
                                      for t, r in zip(native, rids) if t.split("-")[0] in NEUTRAL),
        native_target_states=native_labels(taa, lambda c: c != binder_chain, idx_to_tok, S),
        g_bind_native=g_native, g_bind_neutral=g_neutral, g_bind_all_his_p=g_hp,
        d_all_his=(g_hp - g_neutral) if his else "",
        d_best_interface_his=best["d_protonated"] if best else "",
        best_interface_his=best["residue"] if best else "",
    )
    return row, site_rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--indir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--binder-chain", default="B")
    ap.add_argument("--glob", default="*.cif")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--control", action="append", default=[],
                    help="extra structure as PATH:BINDER_CHAIN (e.g. the PD-L1 design fold shipped with the tool)")
    a = ap.parse_args()

    if not os.environ.get("HBPLUS_PATH"):
        sys.exit("HBPLUS_PATH is unset (the labeller needs HBPLUS); refusing to fall back to the author's path")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    engine = PottsMPNNPHEngine(checkpoint_path=a.ckpt, extended_vocab="v6", out_directory=None,
                               write_fasta=False, write_structures=False)
    print("device:", engine.device, flush=True)
    t2i = engine.model.graph_featurization_module.TOKEN_ENCODING.token_to_idx
    idx_to_tok = {int(v): k for k, v in t2i.items()}

    jobs = [(p, a.binder_chain, "design") for p in sorted(Path(a.indir).glob(a.glob))]
    if a.limit:
        jobs = jobs[:a.limit]
    for c in a.control:
        path, chain = c.rsplit(":", 1)
        jobs.append((Path(path), chain, "control"))

    rows, sites, errors = [], [], 0
    for n, (path, chain, kind) in enumerate(jobs, 1):
        try:
            row, srows = score_one(engine, path, chain, idx_to_tok)
            row = dict(name=path.stem, kind=kind, binder_chain=chain, **row)
            rows.append(row)
            sites += [dict(name=path.stem, **s) for s in srows]
            print("[%d/%d] %s ok: d_all_his=%s best_iface_his=%s" % (
                n, len(jobs), path.stem, row["d_all_his"], row["best_interface_his"]), flush=True)
        except Exception as e:  # noqa: BLE001  one bad structure must not kill the batch
            errors += 1
            print("[%d/%d] %s FAILED: %s" % (n, len(jobs), path.stem, e), flush=True)
            traceback.print_exc()
    for fname, data in (("protonpotts_designs.csv", rows), ("protonpotts_sites.csv", sites)):
        if data:
            with open(out / fname, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(data[0]))
                w.writeheader()
                w.writerows(data)
    (out / "protonpotts_summary.json").write_text(json.dumps(
        dict(n_input=len(jobs), n_scored=len(rows), n_failed=errors, ckpt=a.ckpt,
             torch=torch.__version__, device=str(engine.device)), indent=1))
    print("done: %d scored, %d failed" % (len(rows), errors), flush=True)
    sys.exit(0 if rows else 1)


if __name__ == "__main__":
    main()

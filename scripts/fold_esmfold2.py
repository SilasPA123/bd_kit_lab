#!/usr/bin/env python3
"""
Stage 4 (ESMFold2 mode) — single-sequence structure prediction.

Reads AF3 input JSONs produced by generate_af3_inputs_opt.py, folds each
design with ESMFold2 (Biohub fork), injects confidence metrics into the CIF
so downstream filters (filter_af3_metrics_opt.py, check_hotspot_contacts_opt.py,
filter_stability_opt.py) work without modification.

Output layout mirrors AF3/AlphaFast:
  output_dir/RFD_N/.RFD_N_esmfold2.done     backbone-level resume marker
  output_dir/RFD_N/.{stem}.done              per-prediction marker
  output_dir/RFD_N/{stem}_model.cif          structure

Requires the ESMFold2 venv (Biohub esm + transformers forks). Call with
  ${esmfold2_venv}/bin/python fold_esmfold2_opt.py ...
NOT with the main pipeline venv (fair-esm conflict).

Usage:
    python fold_esmfold2_opt.py \
        --input-dir        /path/to/AF3_INPUT \
        --output-dir       /path/to/AF3 \
        --hf-cache-dir     /path/to/esmfold2_cache \
        --designed-chains  A \
        [--num-loops 3] [--num-sampling-steps 50] \
        [--num-diffusion-samples 1] [--seed 0]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


# ── CIF metric injection ───────────────────────────────────────────────────────

def inject_metrics(
    cif_str: str,
    plddt_per_chain: dict[str, list[float]],
    ptm: float | None,
    iptm: float | None,
) -> str:
    """Append _ma_qa_metric* blocks so AF3-compatible downstream tools can parse scores.

    Writes:
      _ma_qa_metric          — metric definitions (pLDDT, pTM, ipTM)
      _ma_qa_metric_global   — global scores (pTM, ipTM)
      _ma_qa_metric_local    — per-residue pLDDT indexed by chain + residue number
    """
    if "_ma_qa_metric_global" in cif_str:
        return cif_str  # already injected (resume path)

    metric_defs: list[tuple[int, str, str, str, str]] = [
        (1, "pLDDT", "predicted LDDT",    "pLDDT", "local"),
    ]
    global_vals: list[tuple[int, float]] = []
    if ptm is not None:
        metric_defs.append((2, "pTM", "predicted TM-score", "pTM", "global"))
        global_vals.append((2, ptm))
    if iptm is not None:
        metric_defs.append((3, "ipTM", "interface pTM", "ipTM", "global"))
        global_vals.append((3, iptm))

    def_lines = "\n".join(
        f"{i} {name} '{desc}' {typ} {mode}"
        for i, name, desc, typ, mode in metric_defs
    )

    block = (
        "\n#\nloop_\n"
        "_ma_qa_metric.id\n_ma_qa_metric.name\n"
        "_ma_qa_metric.description\n_ma_qa_metric.type\n_ma_qa_metric.mode\n"
        f"{def_lines}\n"
    )

    if global_vals:
        glines = "\n".join(f"{n} 1 {mid} {v:.6f}" for n, (mid, v) in enumerate(global_vals, 1))
        block += (
            "#\nloop_\n"
            "_ma_qa_metric_global.ordinal_id\n_ma_qa_metric_global.model_id\n"
            "_ma_qa_metric_global.metric_id\n_ma_qa_metric_global.metric_value\n"
            f"{glines}\n"
        )

    local_rows: list[str] = []
    ordinal = 1
    for chain_id, values in plddt_per_chain.items():
        for resnum, val in enumerate(values, 1):
            local_rows.append(f"{ordinal} 1 {chain_id} {resnum} 1 {val:.4f}")
            ordinal += 1
    if local_rows:
        block += (
            "#\nloop_\n"
            "_ma_qa_metric_local.ordinal_id\n_ma_qa_metric_local.model_id\n"
            "_ma_qa_metric_local.label_asym_id\n_ma_qa_metric_local.label_seq_id\n"
            "_ma_qa_metric_local.metric_id\n_ma_qa_metric_local.metric_value\n"
            + "\n".join(local_rows) + "\n"
        )

    block += "#\n"
    return cif_str + block


# ── Sequence extraction from AF3 JSON ─────────────────────────────────────────

def sequences_from_json(json_path: Path) -> list[tuple[str, str]]:
    """Return [(chain_id, sequence), ...] from an AF3 input JSON."""
    data = json.loads(json_path.read_text())
    result = []
    for entry in data.get("sequences", []):
        prot = entry.get("protein")
        if prot and "id" in prot and "sequence" in prot:
            result.append((prot["id"], prot["sequence"]))
    return result


def ligands_from_json(json_path: Path) -> list[dict]:
    """Return [{'id':..., 'smiles':... or 'ccd':[...]}, ...] for `ligand` entries of an AF3 input JSON."""
    data = json.loads(json_path.read_text())
    out = []
    for entry in data.get("sequences", []):
        lig = entry.get("ligand")
        if not lig or "id" not in lig:
            continue
        if lig.get("smiles"):
            out.append({"id": lig["id"], "smiles": lig["smiles"]})
        elif lig.get("ccdCodes"):
            out.append({"id": lig["id"], "ccd": list(lig["ccdCodes"])})
    return out


# ── ESMFold2 inference ────────────────────────────────────────────────────────

def load_model(hf_cache_dir: str, revision: str | None = None, offline: bool = True,
               esmc_path: str | None = None):
    """Load ESMFold2 from the local cache.

    revision/offline exist because biohub/ESMFold2's `main` moved to a config written by
    transformers 5.16.0.dev0, which the installed 4.57.6 fork cannot parse
    (DiffusionStructureHeadConfig got an unexpected keyword 'architectures'). An unpinned,
    online from_pretrained() silently fetches that newer revision and then fails. Pin a
    revision whose config.json says transformers_version 4.57.x and stay offline.
    """
    import torch
    from transformers.models.esmfold2.modeling_esmfold2 import ESMFold2Model

    os.environ.setdefault("HF_HOME", hf_cache_dir)
    if offline:
        # Belt and braces only. huggingface_hub reads HF_HUB_OFFLINE into a module constant at
        # IMPORT time, so by here it is already too late to matter — the caller (the adapter's
        # sbatch body) is what actually has to export it. Warn if that did not happen, because
        # the nested ESMC-6B load will otherwise silently go online and repoint the shared cache.
        os.environ["HF_HUB_OFFLINE"] = "1"
        if os.environ.get("_PLAIN_SHELL_OFFLINE") != "1":
            print("  WARNING: HF_HUB_OFFLINE was not exported by the shell; the ESMC-6B load may "
                  "still reach the network and move refs/main in the shared cache.", file=sys.stderr)

    if not torch.cuda.is_available():
        print("ERROR: CUDA not available — ESMFold2 requires a GPU.", file=sys.stderr)
        sys.exit(1)

    print(f"  Loading ESMFold2 from cache: {hf_cache_dir}")
    print(f"  revision={revision or 'main'}  offline={offline}")

    from transformers import AutoConfig

    cfg = AutoConfig.from_pretrained(
        "biohub/ESMFold2", cache_dir=hf_cache_dir,
        revision=revision, local_files_only=offline,
    )
    if esmc_path:
        # ESMFold2.from_pretrained internally runs
        #     model.load_esmc(model.config.esmc_id) -> ESMCModel.from_pretrained(<that id>)
        # with no cache_dir and no revision, so a bare repo id like "biohub/ESMC-6B" is resolved
        # through the hub and lands on whatever refs/main happens to be. Handing it an absolute
        # snapshot directory removes hub resolution entirely, which is the only way to guarantee
        # the ESMC weights match the installed transformers.
        print(f"  esmc_id override -> {esmc_path}")
        cfg.esmc_id = esmc_path

    model = ESMFold2Model.from_pretrained(
        "biohub/ESMFold2", config=cfg, cache_dir=hf_cache_dir,
        revision=revision, local_files_only=offline,
    ).eval().cuda()
    print("  Model ready.")
    return model


def fold_one(
    model,
    chains: list[tuple[str, str]],
    num_loops: int,
    num_sampling_steps: int,
    num_diffusion_samples: int,
    seed: int,
    ligands: list[dict] | None = None,
) -> list[tuple[str, dict[str, list[float]], float | None, float | None]]:
    """Return [(cif_str, plddt_per_chain, ptm, iptm), ...], best sample first.

    ligands (optional) are appended AFTER the protein chains, so the flat pLDDT vector still
    starts with the protein tokens and the per-chain slicing below stays valid.
    """
    import torch
    from esm.models.esmfold2 import (
        ESMFold2InputBuilder, LigandInput, ProteinInput, StructurePredictionInput,
    )

    seqs = [ProteinInput(id=chain_id, sequence=seq) for chain_id, seq in chains]
    seqs += [LigandInput(**lig) for lig in (ligands or [])]
    spi = StructurePredictionInput(sequences=seqs)

    with torch.no_grad():
        result = ESMFold2InputBuilder().fold(
            model, spi,
            num_loops=num_loops,
            num_sampling_steps=num_sampling_steps,
            num_diffusion_samples=num_diffusion_samples,
            seed=seed,
        )

    # num_diffusion_samples > 1 makes fold() return a list of results, one per sample.
    results = list(result) if isinstance(result, (list, tuple)) else [result]
    outs = []
    for res in results:
        cif_str = res.complex.to_mmcif()
        plddt_flat: list[float] = res.plddt.cpu().float().tolist()
        plddt_per_chain: dict[str, list[float]] = {}
        offset = 0
        for chain_id, seq in chains:
            n = len(seq)
            plddt_per_chain[chain_id] = plddt_flat[offset: offset + n]
            offset += n
        ptm = float(res.ptm) if hasattr(res, "ptm") else None
        iptm = float(res.iptm) if hasattr(res, "iptm") else None
        outs.append((cif_str, plddt_per_chain, ptm, iptm))
    # best sample first (iptm, then ptm); the rest keep their order
    outs.sort(key=lambda o: ((o[3] if o[3] is not None else -1.0), (o[2] if o[2] is not None else -1.0)), reverse=True)
    return outs


# ── Per-backbone processing ───────────────────────────────────────────────────

def process_backbone(
    model,
    backbone_dir: Path,
    output_dir: Path,
    *,
    num_loops: int,
    num_sampling_steps: int,
    num_diffusion_samples: int,
    seed: int,
) -> tuple[int, int]:
    """Fold all JSONs in backbone_dir. Returns (done_count, fail_count)."""
    import time

    rfd_name = backbone_dir.name
    backbone_marker = output_dir / f".{rfd_name}_esmfold2.done"

    if backbone_marker.exists():
        n = len(list(backbone_dir.glob("*.json")))
        print(f"  [SKIP] {rfd_name} — already complete")
        return n, 0

    output_dir.mkdir(parents=True, exist_ok=True)
    done_count = fail_count = 0

    for json_path in sorted(backbone_dir.glob("*.json")):
        stem = json_path.stem
        out_cif  = output_dir / f"{stem}_model.cif"
        per_done = output_dir / f".{stem}.done"

        if per_done.exists():
            done_count += 1
            continue

        chains = sequences_from_json(json_path)
        ligands = ligands_from_json(json_path)
        if not chains:
            print(f"  [SKIP] {stem} — no sequences in JSON", file=sys.stderr)
            fail_count += 1
            continue

        t0 = time.time()
        print(f"  [{rfd_name}/{stem}] folding {len(chains)} chain(s) ...", end=" ", flush=True)
        try:
            outs = fold_one(
                model, chains,
                num_loops=num_loops,
                num_sampling_steps=num_sampling_steps,
                num_diffusion_samples=num_diffusion_samples,
                seed=seed,
                ligands=ligands,
            )
            for k, (c_str, c_pl, c_ptm, c_iptm) in enumerate(outs):
                c_str = inject_metrics(c_str, c_pl, c_ptm, c_iptm)
                (out_cif if k == 0 else output_dir / f"{stem}_sample{k}_model.cif").write_text(c_str)
            cif_str, plddt_per_chain, ptm, iptm = outs[0]
            per_done.touch()
            elapsed = time.time() - t0
            mean_plddt = (
                sum(v for vals in plddt_per_chain.values() for v in vals)
                / max(1, sum(len(v) for v in plddt_per_chain.values()))
            )
            ptm_s  = f"{ptm:.3f}"  if ptm  is not None else "N/A"
            iptm_s = f"{iptm:.3f}" if iptm is not None else "N/A"
            print(f"OK in {elapsed:.0f}s  pLDDT={mean_plddt:.1f}  pTM={ptm_s}  ipTM={iptm_s}")
            done_count += 1
        except Exception as exc:
            elapsed = time.time() - t0
            print(f"FAIL in {elapsed:.0f}s — {exc}", file=sys.stderr)
            fail_count += 1

    if fail_count == 0:
        backbone_marker.touch()

    return done_count, fail_count


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(description="Stage 4 (ESMFold2): fold AF3 input JSONs")
    ap.add_argument("--input-dir",             required=True,  type=Path)
    ap.add_argument("--output-dir",            required=True,  type=Path)
    ap.add_argument("--hf-cache-dir",          required=True,  metavar="DIR")
    ap.add_argument("--designed-chains",       required=True,  metavar="LIST",
                    help="Comma-separated designed chain IDs, e.g. 'A' or 'A,C'")
    ap.add_argument("--num-loops",             type=int, default=3)
    ap.add_argument("--num-sampling-steps",    type=int, default=50)
    ap.add_argument("--num-diffusion-samples", type=int, default=1)
    ap.add_argument("--seed",                  type=int, default=0)
    ap.add_argument("--revision",              default=None,
                    help="pin a HF revision whose config matches the installed transformers")
    ap.add_argument("--esmc-path",             default=None,
                    help="absolute path to an ESMC-6B snapshot dir; bypasses hub resolution")
    ap.add_argument("--allow-download",        action="store_true",
                    help="permit contacting HuggingFace (default: offline, cache only)")
    args = ap.parse_args()

    backbone_dirs = sorted(
        d for d in args.input_dir.iterdir() if d.is_dir()
    )
    if not backbone_dirs:
        print(f"ERROR: no backbone directories in {args.input_dir}", file=sys.stderr)
        sys.exit(1)

    n_json = sum(len(list(d.glob("*.json"))) for d in backbone_dirs)
    print(f"  Backbones: {len(backbone_dirs)} | JSON inputs: {n_json}")
    print(f"  Loops: {args.num_loops} | Steps: {args.num_sampling_steps} | "
          f"Samples: {args.num_diffusion_samples} | Seed: {args.seed}")
    print()

    model = load_model(args.hf_cache_dir, args.revision, offline=not args.allow_download,
                       esmc_path=args.esmc_path)
    print()

    total_done = total_fail = 0
    for backbone_dir in backbone_dirs:
        out_bb = args.output_dir / backbone_dir.name
        done, fail = process_backbone(
            model, backbone_dir, out_bb,
            num_loops=args.num_loops,
            num_sampling_steps=args.num_sampling_steps,
            num_diffusion_samples=args.num_diffusion_samples,
            seed=args.seed,
        )
        total_done += done
        total_fail += fail

    print(f"\n  {'─'*60}")
    print(f"  ESMFold2: {total_done} succeeded, {total_fail} failed")
    if total_fail > 0:
        print(f"  WARNING: {total_fail} prediction(s) failed — check stderr above.")
    if total_done == 0:
        print("ERROR: no structures produced.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

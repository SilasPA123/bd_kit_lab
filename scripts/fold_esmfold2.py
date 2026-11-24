#!/usr/bin/env python3
"""ESMFold2 (Biohub fork): single-sequence structure prediction, one shared driver.

Reads one directory per design, each holding AF3-format input JSONs, folds every chain set
with ESMFold2, and writes an mmCIF an AF3-compatible reader can parse. There is no MSA and no
template search: that is the point of this predictor here, and it is why its confidence is a
screen and not a verdict.

The CIF the Biohub fork writes needs three repairs before anything downstream can read it, and
all three happen here so that no consumer has to know about them:

  remap_cif_chains   `to_mmcif()` names the chains A, B, ... in INPUT ORDER, ignoring the ids
                     given in StructurePredictionInput. Without this, a tool that asks for
                     chain B reads whichever chain happened to be second.
  inject_topology    `to_mmcif()` omits `_entry`, `_chem_comp`, `_entity_poly` and
                     `_entity_poly_seq`. A strict sequence-aware mmCIF reader needs those to
                     build the chain at all. Rebuilt from the file's own `_atom_site` rows,
                     and idempotent, so a resume does not double them.
  inject_metrics     the fork writes no confidence at all, so the `_ma_qa_metric*` blocks are
                     appended: the definitions, the global pTM and ipTM, per-residue pLDDT.

pLDDT IS WRITTEN ON AF3'S 0 TO 100 SCALE. The model returns 0 to 1 and this multiplies by 100
on the way out. That is not cosmetic. This script existed as two forks, one that multiplied and
one that did not, both tagging the result `_ma_qa_metric.type pLDDT`, so a threshold of 70
meant "keep the good ones" after one copy and "keep nothing" after the other, with no error and
a confident short list. `scripts/_metrics.py` still converts a fractional file it is handed, for
CIFs already on disk, and says so when it does; a file written here never needs it.

One file per design, one chain means no interface. Two rules the consumers depend on:

  ONE CIF PER DESIGN unless --keep-all-samples. With more than one diffusion sample the fork
  returns one result per sample; they are ranked by ipTM and only the best is written. Every
  consumer counts files to count designs, and three of them glob `*.cif` or `*_model.cif` with
  no exclusion at all, so a second file beside the first becomes a second design: an extra row
  in the metrics CSV, an extra hotspot measurement, an extra number in the funnel.
  ipTM IS OMITTED FOR A SINGLE CHAIN. The fork reports 0.0, which is not "no interface" but a
  number that sorts below every real complex, so a monomer fold would read as a bad binder
  instead of as not applicable. `_metrics.py` keeps a monomer's ipTM null for that same reason;
  this is the end that has to produce the null.

Requires the ESMFold2 venv (Biohub `esm` and `transformers` forks), NOT the main pipeline venv,
which has fair-esm and will import the wrong package. Call it as

    ${esmfold2_venv}/bin/python fold_esmfold2.py
        --input-dir    /path/to/AF3_INPUT
        --output-dir   /path/to/out
        --hf-cache-dir /path/to/esmfold2_cache
        [--num-loops 3] [--num-sampling-steps 50] [--num-diffusion-samples 1] [--seed 0]
        [--model-label ESMFold2] [--prediction-type single] [--write-runtime]
        [--keep-all-samples] [--flat]

Two input layouts, chosen by --flat and never guessed. The default mirrors AF3 and AlphaFast
(a directory per design, in and out), so a filter written for one reads the other. --flat is one
directory of JSONs with the CIFs written beside each other, which is bd_redesign's shape: there
is one input structure there and no backbone to group by.

    output_dir/<design>/.<design>_esmfold2.done   design-level resume marker
    output_dir/<design>/.<stem>.done              per-prediction marker
    output_dir/<design>/<stem>_model.cif          structure
    output_dir/<design>/.runtime/<stem>.json      only with --write-runtime
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import string
import sys
from pathlib import Path

# The other half of the OOM mitigation that _free_cuda() is one half of: a caching allocator
# that can grow a segment instead of reserving a new one fragments far less across folds of
# very different sizes, which is this predictor's whole workload. It has to be set BEFORE torch
# builds its allocator, so it is here at import time rather than left to a caller's export, and
# setdefault means a shell that already exported it still wins. Ported from bd_redesign, where
# a ~1500-residue homo-trimer needed both halves.
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")


# ── What the Biohub fork's to_mmcif() leaves out or gets wrong ──────────────────
#
# Ported verbatim on 2026-11-23 from the campaign pipelines, where all three had been
# running for months while this copy went without them. They repair an upstream writer;
# they are not a scientific choice, which is the argument for them living in one place.

def write_runtime_record(runtime_dir: Path, name: str, design: str, model: str,
                         ptype: str, start_iso: str, end_iso: str,
                         runtime_s: int, exit_code: int,
                         input_json: str, output_cif: str) -> None:
    runtime_dir.mkdir(parents=True, exist_ok=True)
    (runtime_dir / f"{name}.json").write_text(json.dumps({
        "design_id": design, "sequence_id": name, "model": model,
        "prediction_type": ptype, "start_iso": start_iso, "end_iso": end_iso,
        "runtime_s": runtime_s, "exit_code": exit_code,
        "input_json": input_json, "output_cif": output_cif,
    }))


def remap_cif_chains(cif_str: str, chains: list[tuple[str, str]]) -> str:
    """Remap sequential CIF chain IDs (A, B, …) to the actual input chain IDs.

    ESMFold2's to_mmcif() assigns A, B, … in input order regardless of the IDs
    in StructurePredictionInput. This remaps ATOM/HETATM records so downstream
    tools (rmsd.py, pdb_utils.py) see the chain IDs they expect.
    """
    sequential = list(string.ascii_uppercase[: len(chains)])
    actual = [c[0] for c in chains]
    mapping = {s: a for s, a in zip(sequential, actual) if s != a}
    if not mapping:
        return cif_str

    col_map: dict[str, int] = {}
    col_names: list[str] = []
    in_atom_loop = False

    out: list[str] = []
    for line in cif_str.splitlines(keepends=True):
        stripped = line.strip()

        if stripped == "loop_":
            col_names = []
            col_map = {}
            in_atom_loop = False
            out.append(line)
            continue

        if stripped.startswith("_atom_site."):
            col_map[stripped] = len(col_names)
            col_names.append(stripped)
            in_atom_loop = True
            out.append(line)
            continue

        if in_atom_loop and stripped.startswith("_") and not stripped.startswith("_atom_site."):
            in_atom_loop = False

        if in_atom_loop and (stripped.startswith("ATOM") or stripped.startswith("HETATM")):
            parts = stripped.split()
            for col_key in ("_atom_site.label_asym_id", "_atom_site.auth_asym_id"):
                col_idx = col_map.get(col_key)
                if col_idx is not None and col_idx < len(parts) and parts[col_idx] in mapping:
                    parts[col_idx] = mapping[parts[col_idx]]
            out.append(" ".join(parts) + "\n")
            continue

        out.append(line)

    return "".join(out)


_ONE_TO_THREE = {
    "A": "ALA", "R": "ARG", "N": "ASN", "D": "ASP", "C": "CYS",
    "Q": "GLN", "E": "GLU", "G": "GLY", "H": "HIS", "I": "ILE",
    "L": "LEU", "K": "LYS", "M": "MET", "F": "PHE", "P": "PRO",
    "S": "SER", "T": "THR", "W": "TRP", "Y": "TYR", "V": "VAL",
}


def inject_topology(cif_str: str) -> str:
    """Add the polymer-description mmCIF blocks that the Biohub fork's
    to_mmcif() omits (_entry/_chem_comp/_entity_poly/_entity_poly_seq),
    reconstructed from the file's own _atom_site rows. Idempotent."""
    lines = cif_str.splitlines(keepends=True)
    col: dict[str, int] = {}
    names: list[str] = []
    in_atom = False
    ent_res: dict[str, list[tuple[int, str]]] = {}
    ent_seen: dict[str, set[int]] = {}
    asym_ent: dict[str, str] = {}
    asym_order: list[str] = []
    comps: list[str] = []
    comps_seen: set[str] = set()

    for raw in lines:
        s = raw.strip()
        if s == "loop_":
            names = []
            col = {}
            in_atom = False
            continue
        if s.startswith("_atom_site."):
            col[s] = len(names)
            names.append(s)
            in_atom = True
            continue
        if in_atom and s.startswith("_") and not s.startswith("_atom_site."):
            in_atom = False
        if in_atom and (s.startswith("ATOM") or s.startswith("HETATM")):
            p = s.split()
            try:
                asym = p[col["_atom_site.label_asym_id"]]
                ent  = p[col["_atom_site.label_entity_id"]]
                seqn = int(p[col["_atom_site.label_seq_id"]])
                comp = p[col["_atom_site.label_comp_id"]]
            except (KeyError, IndexError, ValueError):
                continue
            if asym not in asym_ent:
                asym_ent[asym] = ent
                asym_order.append(asym)
            seen = ent_seen.setdefault(ent, set())
            if seqn not in seen:
                seen.add(seqn)
                ent_res.setdefault(ent, []).append((seqn, comp))
            if comp not in comps_seen:
                comps_seen.add(comp)
                comps.append(comp)

    if not ent_res:
        return cif_str

    three_to_one = {v: k for k, v in _ONE_TO_THREE.items()}
    ent_ids = sorted(ent_res.keys(), key=lambda x: (len(x), x))

    blocks: list[str] = []

    if "_entry.id" not in cif_str:
        blocks.append("_entry.id pred\n#\n")

    if "_chem_comp.id" not in cif_str:
        cc = ["loop_\n_chem_comp.id\n_chem_comp.type\n"]
        cc += [f"{c} 'L-peptide linking'\n" for c in comps]
        blocks.append("".join(cc) + "#\n")

    if "_entity_poly.entity_id" not in cif_str:
        ep = ["loop_\n_entity_poly.entity_id\n_entity_poly.type\n"
              "_entity_poly.pdbx_seq_one_letter_code_can\n"]
        for e in ent_ids:
            one = "".join(three_to_one.get(c, "X") for _, c in sorted(ent_res[e]))
            ep.append(f"{e} polypeptide(L) {one}\n")
        blocks.append("".join(ep) + "#\n")

    if "_entity_poly_seq." not in cif_str:
        eps = ["loop_\n_entity_poly_seq.entity_id\n_entity_poly_seq.num\n_entity_poly_seq.mon_id\n"]
        for e in ent_ids:
            eps += [f"{e} {num} {comp}\n" for num, comp in sorted(ent_res[e])]
        blocks.append("".join(eps) + "#\n")

    if not blocks:
        return cif_str

    topo = "".join(blocks)
    insert_at = next((i + 1 for i, raw in enumerate(lines) if raw.startswith("data_")), 0)
    return "".join(lines[:insert_at]) + topo + "".join(lines[insert_at:])


# ── CIF metric injection ───────────────────────────────────────────────────────

def inject_metrics(
    cif_str: str,
    plddt_per_chain: dict[str, list[float]],
    ptm: float | None,
    iptm: float | None,
    chains: list[tuple[str, str]] | None = None,
) -> str:
    """Append _ma_qa_metric* blocks so AF3-compatible downstream tools can parse scores.

    Writes:
      _ma_qa_metric          metric definitions (pLDDT, pTM, ipTM)
      _ma_qa_metric_global   global scores (pTM, ipTM)
      _ma_qa_metric_local    per-residue pLDDT indexed by chain + residue number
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

    # `label_comp_id` is part of AF3's own `_ma_qa_metric_local`, so a reader built for AF3
    # finds the column set it expects. `_metrics.py` reads this loop BY COLUMN NAME, which
    # is why adding a column is safe here and would not be under positional parsing.
    seq_by_chain = {cid: seq for cid, seq in (chains or [])}
    local_rows: list[str] = []
    ordinal = 1
    for chain_id, values in plddt_per_chain.items():
        seq = seq_by_chain.get(chain_id, "")
        for resnum, val in enumerate(values, 1):
            one = seq[resnum - 1].upper() if resnum - 1 < len(seq) else ""
            comp_id = _ONE_TO_THREE.get(one, "UNK")
            local_rows.append(f"{ordinal} 1 {chain_id} {comp_id} {resnum} 1 {val:.4f}")
            ordinal += 1
    if local_rows:
        block += (
            "#\nloop_\n"
            "_ma_qa_metric_local.ordinal_id\n_ma_qa_metric_local.model_id\n"
            "_ma_qa_metric_local.label_asym_id\n_ma_qa_metric_local.label_comp_id\n"
            "_ma_qa_metric_local.label_seq_id\n"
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
            # AF3's own convention for identical chains is ONE entry whose `id` is a list, which
            # is how a generator avoids duplicating a multi-MB cached MSA per chain and avoids
            # AF3's "missing unpaired MSA" error on the later ones. Expanded back to one entry
            # per real chain here, because fold_one needs a chain per sequence and ProteinInput
            # would otherwise be handed a list where a chain id belongs. A plain string falls
            # through unchanged. Ported from bd_redesign, whose generate_inputs.py groups.
            ids = prot["id"]
            if isinstance(ids, list):
                result.extend((cid, prot["sequence"]) for cid in ids)
            else:
                result.append((ids, prot["sequence"]))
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


def _free_cuda() -> None:
    """Release GPU memory between folds.

    ESMFold2 is the one predictor here that folds every design inside ONE persistent process:
    AF3 and AlphaFast start a fresh container per design, so they cannot cascade. Without this,
    an OOM on a large multi-chain assembly leaves memory reserved and every design after it
    fails immediately, turning one bad fold into a lost run. Ported from bd_redesign, where a
    homo-trimer of ~1500 residues found it. Never raises: a driver that died trying to free
    memory would be worse than the leak.
    """
    try:
        import gc

        import torch
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


# ── ESMFold2 inference ────────────────────────────────────────────────────────

def load_model(hf_cache_dir: str, revision=None, offline: bool = True, esmc_path=None):
    """Delegates to the shared ESMFold2 runtime (pinned revision, offline guard, ESMC override, compat check).
    Do not reimplement model loading in a pipeline. See esmfold2_module/README.md.
    `revision` and `esmc_path` are accepted for old callers and ignored: the lock file owns them."""
    import os
    import sys
    mod = os.environ.get("ESMFOLD2_MODULE_DIR", "/hpc/group/dhvi/AzoiteiLab/spa29/esmfold2_module")
    if mod not in sys.path:
        sys.path.insert(0, mod)
    from esmfold2_runtime import load_model as _shared_load_model
    return _shared_load_model(hf_cache_dir, allow_download=not offline)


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
        cif_str = remap_cif_chains(cif_str, chains)
        # x100 so this is AF3's scale, the one every threshold in the repos is written in. See
        # the module docstring: the two forks of this file disagreed here and nothing said so.
        plddt_flat: list[float] = [v * 100.0 for v in res.plddt.cpu().float().tolist()]
        plddt_per_chain: dict[str, list[float]] = {}
        offset = 0
        for chain_id, seq in chains:
            n = len(seq)
            plddt_per_chain[chain_id] = plddt_flat[offset: offset + n]
            offset += n
        ptm = float(res.ptm) if hasattr(res, "ptm") else None
        iptm = float(res.iptm) if hasattr(res, "iptm") else None
        # A single chain has no interface, and the fork reports 0.0 rather than nothing for it.
        # None is what makes inject_metrics OMIT the row, so a reader records NA instead of a
        # zero that sorts below every real complex. _metrics.py keeps a monomer's iptm null for
        # the same reason; this is the end that has to produce the null. The campaign copies all
        # had this line and the kit lineage did not, so a monomer fold here wrote ipTM 0.000.
        if len(chains) <= 1:
            iptm = None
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
    model_label: str = "ESMFold2",
    prediction_type: str = "single",
    write_runtime: bool = False,
    keep_all_samples: bool = False,
    flat: bool = False,
) -> tuple[int, int]:
    """Fold all JSONs in backbone_dir. Returns (done_count, fail_count).

    flat=True is the one-directory layout (bd_redesign): the JSONs are the whole input and the
    CIFs go straight into output_dir, so there is no design group to mark as complete and the
    group-level resume marker is skipped. The per-design `.<stem>.done` markers are what resume
    reads in that layout, and they are written either way.
    """
    import time

    def _record(name, start_iso, elapsed, exit_code, out_path, in_json):
        """The benchmark sidecar, written only when asked for: a run that nobody is
        benchmarking should not leave a .runtime/ directory behind.

        `design_id` is the backbone the sequence was designed on, which is the directory in the
        nested layout. In the flat layout that directory is the whole input set (`AF3_INPUT`),
        which is not a design, so the design and the sequence are the same name there.
        """
        if not write_runtime:
            return
        design = name if flat else backbone_dir.name
        write_runtime_record(
            output_dir / ".runtime", name, design, model_label, prediction_type,
            start_iso, datetime.datetime.now().isoformat(timespec="seconds"),
            int(round(elapsed)), exit_code, in_json, out_path)

    rfd_name = backbone_dir.name
    backbone_marker = output_dir / f".{rfd_name}_esmfold2.done"

    if backbone_marker.exists():
        n = len(list(backbone_dir.glob("*.json")))
        print(f"  [SKIP] {rfd_name}: already complete")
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
            print(f"  [SKIP] {stem}: no sequences in JSON", file=sys.stderr)
            fail_count += 1
            # Recorded, like any other failure: a benchmark that drops this row reports a
            # smaller denominator than the one it actually ran.
            _record(stem, datetime.datetime.now().isoformat(timespec="seconds"),
                    0.0, 1, "", str(json_path))
            continue

        t0 = time.time()
        start_iso = datetime.datetime.now().isoformat(timespec="seconds")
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
            # One file per design by default, the best sample, because that is what every
            # consumer's glob counts as a design. Three of them match `*_model.cif` or even
            # `*.cif` with no exclusion at all, so a second file beside the first silently
            # becomes a second design: an extra row in the metrics CSV, an extra hotspot
            # measurement, an extra entry in the funnel count. --keep-all-samples asks for them.
            for k, (c_str, c_pl, c_ptm, c_iptm) in enumerate(outs):
                if k and not keep_all_samples:
                    break
                # topology first, then the metrics: inject_topology rebuilds its blocks from the
                # `_atom_site` rows, and inject_metrics appends after everything.
                c_str = inject_topology(c_str)
                c_str = inject_metrics(c_str, c_pl, c_ptm, c_iptm, chains)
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
            _record(stem, start_iso, elapsed, 0, str(out_cif), str(json_path))
            done_count += 1
        except Exception as exc:
            elapsed = time.time() - t0
            print(f"FAIL in {elapsed:.0f}s: {exc}", file=sys.stderr)
            _record(stem, start_iso, elapsed, 1, "", str(json_path))
            fail_count += 1
        finally:
            # After every design, success or not: the failure that matters is an OOM, and that
            # is exactly the case where the memory is still held when the next design starts.
            _free_cuda()

    if fail_count == 0 and not flat:
        backbone_marker.touch()

    return done_count, fail_count


# ── Main ──────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    """The CLI as a value. Separate from main() so a test can ask what this script takes
    without running it: `launch.build_parser()` in the kit exists for the same reason, and
    a test that instead kept its own copy of the flag list would pin the copy."""
    ap = argparse.ArgumentParser(description="ESMFold2 (Biohub fork): fold AF3-format input JSONs")
    ap.add_argument("--input-dir",             required=True,  type=Path)
    ap.add_argument("--output-dir",            required=True,  type=Path)
    ap.add_argument("--hf-cache-dir",          required=True,  metavar="DIR")
    ap.add_argument("--designed-chains",       default="",     metavar="LIST",
                    help="RECORDED, NOT USED HERE. Every chain in the input is folded; which "
                         "chain a score is averaged over is decided downstream, by "
                         "scripts/_metrics.py --designed-chains. Accepted so a caller that "
                         "passes it does not fail")
    ap.add_argument("--num-loops",             type=int, default=3)
    ap.add_argument("--num-sampling-steps",    type=int, default=50)
    ap.add_argument("--num-diffusion-samples", type=int, default=1)
    ap.add_argument("--seed",                  type=int, default=0)
    # Both of these are ACCEPTED AND IGNORED, and the help has to say so. The pin lives in the
    # shared runtime's esmfold2.lock.json, which is the only place it can live and still be one
    # pin for every pipeline; a flag that silently loses to a lock file is how a job runs on a
    # revision nobody chose. They stay in the parser because the adapter still renders them and
    # an old script should not start failing on an argument it has always passed.
    ap.add_argument("--revision",              default=None,
                    help="IGNORED. esmfold2_module/esmfold2.lock.json owns the revision")
    ap.add_argument("--esmc-path",             default=None,
                    help="IGNORED. The lock file owns the ESMC snapshot path too")
    ap.add_argument("--model-label",           default="ESMFold2", metavar="NAME",
                    help="model name written to the runtime sidecars (--write-runtime)")
    ap.add_argument("--prediction-type",       default="single",   metavar="KIND",
                    help="what this run is, for the sidecars: single, monomer, complex, binder")
    ap.add_argument("--write-runtime",         action="store_true",
                    help="write per-prediction runtime and provenance JSON under <out>/.runtime/")
    ap.add_argument("--flat",                  action="store_true",
                    help="--input-dir holds the JSONs directly and the CIFs are written beside "
                         "each other in --output-dir, with no directory per design. Not sniffed: "
                         "a directory can hold both, and guessing wrong folds the wrong set")
    ap.add_argument("--keep-all-samples",      action="store_true",
                    help="with --num-diffusion-samples > 1, also write the samples that were "
                         "not the best as <design>_sample<k>_model.cif. OFF by default: a "
                         "consumer counting *.cif reads each of them as another design")
    ap.add_argument("--allow-download",        action="store_true",
                    help="permit contacting HuggingFace (default: offline, cache only)")
    return ap


def main() -> None:
    ap = build_parser()
    args = ap.parse_args()

    # Two input layouts, and which one it is is said by the caller rather than guessed. A
    # directory holding both subdirectories and loose JSONs is a real possibility (an aborted
    # run, a stray file), and a driver that sniffed its way to the wrong answer would fold the
    # wrong set and write its CIFs in the wrong place, both without an error.
    if args.flat:
        backbone_dirs = [args.input_dir]
        n_json = len(list(args.input_dir.glob("*.json")))
        if not n_json:
            print(f"ERROR: no JSON inputs in {args.input_dir}", file=sys.stderr)
            sys.exit(1)
        print(f"  Flat input | JSON inputs: {n_json}")
    else:
        backbone_dirs = sorted(
            d for d in args.input_dir.iterdir() if d.is_dir()
        )
        if not backbone_dirs:
            print(f"ERROR: no backbone directories in {args.input_dir}. For one directory of "
                  f"JSONs with the CIFs written beside them, pass --flat.", file=sys.stderr)
            sys.exit(1)

        n_json = sum(len(list(d.glob("*.json"))) for d in backbone_dirs)
        print(f"  Backbones: {len(backbone_dirs)} | JSON inputs: {n_json}")
    print(f"  Loops: {args.num_loops} | Steps: {args.num_sampling_steps} | "
          f"Samples: {args.num_diffusion_samples} | Seed: {args.seed}")
    # Said out loud every run, because this is the number a threshold is compared against and
    # it used to differ between two copies of this file with nothing on screen to tell you.
    print("  pLDDT written on AF3's 0-100 scale | chain ids remapped to the input's")
    if args.revision or args.esmc_path:
        print("  NOTE: --revision and --esmc-path are ignored; the shared runtime's "
              "esmfold2.lock.json owns the pin.")
    print()

    model = load_model(args.hf_cache_dir, args.revision, offline=not args.allow_download,
                       esmc_path=args.esmc_path)
    print()

    total_done = total_fail = 0
    for backbone_dir in backbone_dirs:
        out_bb = args.output_dir if args.flat else args.output_dir / backbone_dir.name
        done, fail = process_backbone(
            model, backbone_dir, out_bb,
            num_loops=args.num_loops,
            num_sampling_steps=args.num_sampling_steps,
            num_diffusion_samples=args.num_diffusion_samples,
            seed=args.seed,
            model_label=args.model_label,
            prediction_type=args.prediction_type,
            write_runtime=args.write_runtime,
            keep_all_samples=args.keep_all_samples,
            flat=args.flat,
        )
        total_done += done
        total_fail += fail

    print(f"\n  {'─'*60}")
    print(f"  ESMFold2: {total_done} succeeded, {total_fail} failed")
    if total_fail > 0:
        print(f"  WARNING: {total_fail} prediction(s) failed, check stderr above.")
    if total_done == 0:
        print("ERROR: no structures produced.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

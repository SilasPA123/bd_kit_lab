#!/usr/bin/env python3
"""Confidence metrics out of one predicted structure, on the cluster.

Ported from `pipeline_opt_v2/scripts/cif_metrics_opt.py` (stage 4.6), which is the version that
scored the 8734 structures behind that pipeline's curated set. Kept: the three-loop mmCIF read, the
JSON sidecar fallback, and pLDDT averaged over the DESIGNED chain only. Dropped: ipSAE, pDockQ and
the Ramachandran check, all three of which need either numpy or a second module, and none of which
is computed here yet (`filter_structures.py` says so rather than reporting a blank column as if it
were a zero).

Where the numbers live, which differs by predictor and by version:

    AF3           *_summary_confidences.json   iptm, ptm, ranking_score, has_clash
                  <name>_model.cif             _ma_qa_metric_local  pLDDT per residue
    AlphaFast     *_summary_conf.json          same keys, different file name
    ESMFold2      <name>_model.cif             _ma_qa_metric* blocks injected by the kit's driver,
                                               and NO sidecar at all

So neither source alone is enough: a CIF-only reader misses ipTM on newer AF3, and a JSON-only
reader scores nothing from ESMFold2. This reads the CIF first and fills the gaps from the sidecar.

One honest limitation. `_ma_qa_metric_local.label_asym_id` is the LABEL chain id, while the
coordinates and the hotspot filter use the AUTH id. In this kit's own funnel they are the same
letters (A target, B binder, written by `rfd3_to_pdb.py`), so the mean pLDDT is of the chain it
says. For a structure from somewhere else that is an assumption, and `designed_chains` is how you
correct it.

Stdlib only.
"""
import json
from pathlib import Path

try:
    from _structio import parse_loop
except ImportError:                                  # imported as a module from the repo
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _structio import parse_loop

#: Sidecar names, in the order they are tried. AF3 and AlphaFast disagree on the suffix.
SUMMARY_SUFFIXES = ("_summary_confidences.json", "_summary_conf.json")

#: What a filter may rank or gate on. Anything else is a typo, and a typo that silently gates on
#: nothing is how a funnel ends up with no funnel.
FIELDS = ("iptm", "ptm", "plddt", "ranking_score", "has_clash")

#: Not a metric: it says the pLDDT in this file was on the 0 to 1 scale and was multiplied by 100.
#: See the comment where it is set. Readers show it; nothing gates on it.
SCALE_FLAG = "plddt_rescaled"


def stem(path):
    """`x_model.cif` -> `x`, which is the prefix its sidecar files share."""
    s = Path(str(path).replace(".gz", "")).stem
    return s[:-6] if s.endswith("_model") else s


def read_summary(path):
    """The confidence sidecar JSON next to a CIF, or {} when there is none."""
    p = Path(path)
    for suffix in SUMMARY_SUFFIXES:
        cand = p.parent / (stem(p) + suffix)
        if cand.is_file():
            try:
                d = json.loads(cand.read_text(errors="replace"))
            except ValueError:
                return {}
            return d if isinstance(d, dict) else {}
    return {}


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def cif_metrics(path, designed_chains=("B",)):
    """{iptm, ptm, plddt, ranking_score, has_clash, source} for one predicted structure.

    Every value is None when the file does not carry it. None is not zero: a monomer has no ipTM at
    all, and a gate that read that as 0.0 would reject it for failing a question it was never asked.
    """
    designed = [c for c in (designed_chains or ()) if c]
    out = {k: None for k in FIELDS}
    out["source"] = []

    # 1. metric id -> name, and which id is pLDDT.
    id_to_name, plddt_id = {}, None
    for r in parse_loop(path, "_ma_qa_metric"):
        mid, name = r.get("_ma_qa_metric.id"), r.get("_ma_qa_metric.name")
        if mid is None or name is None:
            continue
        try:
            id_to_name[int(mid)] = name
        except ValueError:
            continue
        if name.lower() == "plddt":
            plddt_id = int(mid)

    # 2. global metrics, named through that table.
    for r in parse_loop(path, "_ma_qa_metric_global"):
        mid = r.get("_ma_qa_metric_global.metric_id")
        val = _num(r.get("_ma_qa_metric_global.metric_value"))
        if mid is None or val is None:
            continue
        try:
            name = id_to_name.get(int(mid), "").lower()
        except ValueError:
            continue
        if name in ("iptm", "ptm") and out.get(name) is None:
            out[name] = val
            out["source"].append("cif")

    # 3. per-residue pLDDT, averaged over the designed chain(s) only.
    if plddt_id is not None:
        vals = []
        for r in parse_loop(path, "_ma_qa_metric_local"):
            if _num(r.get("_ma_qa_metric_local.metric_id")) != float(plddt_id):
                continue
            chain = r.get("_ma_qa_metric_local.label_asym_id")
            if designed and chain not in designed:
                continue
            v = _num(r.get("_ma_qa_metric_local.metric_value"))
            if v is not None:
                vals.append(v)
        if vals:
            mean = sum(vals) / len(vals)
            # ONE SCALE, and it is AF3's. Both predictors write `_ma_qa_metric.type pLDDT` and
            # used to disagree about the units: AF3 writes 69.71, 91.96, 97.29 and the ESMFold2
            # driver wrote 0.5655, 0.5709, 0.6327. Nothing in the file says which, so `--min-plddt
            # 70` meant "keep the good ones" after AF3 and "keep nothing" after ESMFold2, with no
            # error and a confident short list. Checked on real files from both, 2026-11-20.
            #
            # Fixed at the source on 2026-11-23: `fold_esmfold2.py` now multiplies by 100 on the
            # way out, so a FILE WRITTEN FROM NOW ON never needs this. The conversion stays for
            # the CIFs already on disk, which are the whole 2026-11-20 run and everything the
            # campaign pipelines wrote before adopting the merged driver. Removing it would make
            # those files silently fail every gate instead.
            #
            # pLDDT is a percentage by convention (AF3, the AFDB, and the thresholds this lab
            # already uses), so the fractional form is the one converted. The test is every value
            # being at most 1.0: a real 0-100 structure where no residue exceeds 1.0 would mean no
            # atom was placed at all, which is not a thing a predictor emits. The decision is
            # recorded rather than made quietly, because a scale guessed in silence is how this got
            # here in the first place.
            if max(vals) <= 1.0:
                mean *= 100.0
                out["plddt_rescaled"] = True
            out["plddt"] = mean
            out["source"].append("cif")

    # 4. the sidecar fills what the CIF did not carry.
    s = read_summary(path)
    for key, jkey in (("iptm", "iptm"), ("ptm", "ptm"), ("ranking_score", "ranking_score")):
        if out.get(key) is None and jkey in s:
            out[key] = _num(s[jkey])
            out["source"].append("json")
    if "has_clash" in s:
        out["has_clash"] = _num(s["has_clash"])
        out["source"].append("json")

    out["source"] = ",".join(sorted(set(out["source"]))) or "none"
    return out

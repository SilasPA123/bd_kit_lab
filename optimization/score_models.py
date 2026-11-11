#!/usr/bin/env python3
"""Score binder-target models from AF3 / AlphaFast / ESMFold2 output. Standard library only; runs locally or on a CPU node.

    python score_models.py --root <dir with *_model.cif> --binder D --targets human:A,B,C mouse:A,B,C --predictor af3 --out scores.csv

A model file is named <design>_<target>_model.cif (the optimization module writes its inputs that way). Per model it writes:
  ipsae           Dunbrack 2025 ipSAE, binder vs all target chains (max over both directions; PAE cutoff 10 A)   [AF3 only: needs PAE]
  ipsae_chainmax  best binder-to-single-target-chain ipSAE                                                          [AF3 only]
  pdockq          Bryant 2022 pDockQ from CB contacts < 8 A and the mean pLDDT of interface residues
  iptm, ptm       from summary_confidences.json (AF3) or the injected _ma_qa_metric_global block (ESMFold2)
  pair_iptm       max over target chains of the binder-vs-chain ipTM                                                 [AF3 only]
  plddt           mean pLDDT of the binder chain (0-100);  iface_plddt  mean pLDDT of interface residues
Top-ranked sample only (seed-/sample- sub-folders are ignored). Rows already present in --out are skipped, so it can be re-run while
predictions are still finishing.
"""
import argparse
import csv
import glob
import json
import math
import os

FIELDS = ["design", "target", "predictor", "ipsae", "ipsae_chainmax", "pdockq", "n_contacts", "iface_plddt", "plddt", "iptm", "ptm", "pair_iptm", "model"]


def _jload(p):
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def parse_cif(path):
    """-> (order [(chain, resnum)], res {(chain, resnum): {name, pl, CA, CB}}, global_metrics {name: value}, local_plddt {(chain, resnum): v})"""
    cols, res, order = [], {}, []
    glob_defs, glob_vals, loc = {}, [], {}
    section = None
    gcols, lcols = [], []
    for raw in open(path):
        l = raw.rstrip("\n")
        if l.startswith("loop_"):
            section = None
            continue
        if l.startswith("_atom_site."):
            cols.append(l.strip()[len("_atom_site."):])
            section = "atom"
            continue
        if l.startswith("_ma_qa_metric_global."):
            gcols.append(l.strip().split(".", 1)[1]); section = "g"; continue
        if l.startswith("_ma_qa_metric_local."):
            lcols.append(l.strip().split(".", 1)[1]); section = "l"; continue
        if l.startswith("_ma_qa_metric."):
            section = "def"; continue
        if l.startswith("#") or l.startswith("_"):
            if not l.startswith("_atom_site") and not l.startswith("_ma_"):
                section = None
            continue
        t = l.split()
        if not t:
            continue
        if section == "atom" and t[0] in ("ATOM", "HETATM") and len(t) >= len(cols):
            ix = dict(zip(cols, t))
            if ix.get("group_PDB") != "ATOM" or ix.get("type_symbol") == "H":
                continue
            c = ix.get("label_asym_id") or ix.get("auth_asym_id")
            n = int(ix["label_seq_id"])
            key = (c, n)
            if key not in res:
                res[key] = {"name": ix["label_comp_id"], "pl": float(ix["B_iso_or_equiv"])}
                order.append(key)
            an = ix["label_atom_id"].strip('"')
            if an in ("CA", "CB"):
                res[key][an] = (float(ix["Cartn_x"]), float(ix["Cartn_y"]), float(ix["Cartn_z"]))
        elif section == "def" and len(t) >= 2 and t[0].isdigit():
            glob_defs[t[0]] = t[1].strip("'\"")
        elif section == "g" and len(t) >= len(gcols):
            d = dict(zip(gcols, t))
            glob_vals.append((d.get("metric_id"), float(d.get("metric_value", "nan"))))
        elif section == "l" and len(t) >= len(lcols):
            d = dict(zip(lcols, t))
            loc[(d["label_asym_id"], int(d["label_seq_id"]))] = float(d["metric_value"])
    gm = {glob_defs.get(i, i): v for i, v in glob_vals}
    return order, res, gm, loc


def _d0(n):
    return max(1.0, 1.24 * (max(n, 27) - 15) ** (1.0 / 3.0) - 1.8)


def _ipsae_dir(pae, idx1, idx2, cutoff=10.0):
    best = 0.0
    for i in idx1:
        row = pae[i]
        valid = [j for j in idx2 if row[j] < cutoff]
        if not valid:
            continue
        d0 = _d0(len(valid))
        best = max(best, sum(1.0 / (1.0 + (row[j] / d0) ** 2) for j in valid) / len(valid))
    return best


def _cb(r):
    return r.get("CA") if r["name"] == "GLY" else (r.get("CB") or r.get("CA"))


def _pdockq(res, binder_keys, target_keys):
    pa = [(k, _cb(res[k])) for k in binder_keys if _cb(res[k])]
    pb = [(k, _cb(res[k])) for k in target_keys if _cb(res[k])]
    contacts, iface = 0, set()
    for ka, a in pa:
        for kb, b in pb:
            if (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2 < 64.0:
                contacts += 1
                iface.add(ka)
                iface.add(kb)
    if not contacts:
        return 0.0, 0, 0.0
    mp = sum(res[k]["pl"] for k in iface) / len(iface)
    x = mp * math.log10(contacts)
    return 0.724 / (1 + math.exp(-0.052 * (x - 152.611))) + 0.018, contacts, mp


def score_model(model, predictor, binder, tchains):
    order, res, gm, loc = parse_cif(model)
    chains = []
    for c, _ in order:
        if c not in chains:
            chains.append(c)
    if binder not in chains or any(t not in chains for t in tchains):
        return None
    if loc:                                                 # ESMFold2 injects pLDDT as a local metric (0-1 or 0-100)
        top = max(loc.values())
        for k, v in loc.items():
            if k in res:
                res[k]["pl"] = v * (100.0 if top <= 1.5 else 1.0)
    bkeys = [k for k in order if k[0] == binder]
    tkeys = [k for k in order if k[0] in tchains]
    pdq, ncon, ipl = _pdockq(res, bkeys, tkeys)
    row = {"predictor": predictor, "pdockq": round(pdq, 4), "n_contacts": ncon, "iface_plddt": round(ipl, 1),
           "plddt": round(sum(res[k]["pl"] for k in bkeys) / max(1, len(bkeys)), 1)}
    base = model[:-len("_model.cif")]
    summ = base + "_summary_confidences.json"
    conf = base + "_confidences.json"
    sj = _jload(summ) if os.path.exists(summ) else {}
    row["iptm"] = sj.get("iptm", gm.get("ipTM"))
    row["ptm"] = sj.get("ptm", gm.get("pTM"))
    if sj.get("chain_pair_iptm"):
        # AF3 orders the matrix like the input chains; rebuild that order from the model's chain list
        bi = chains.index(binder)
        vals = [sj["chain_pair_iptm"][bi][chains.index(t)] for t in tchains if chains.index(t) < len(sj["chain_pair_iptm"][bi])]
        row["pair_iptm"] = max(vals) if vals else None
    if os.path.exists(conf):
        cj = _jload(conf)
        pae, tc = cj["pae"], cj["token_chain_ids"]
        if len(tc) == len(order) and len(pae) == len(order):
            idx = {c: [k for k, t in enumerate(tc) if t == c] for c in chains}
            tall = [k for t in tchains for k in idx[t]]
            ab = _ipsae_dir(pae, idx[binder], tall)
            ba = _ipsae_dir(pae, tall, idx[binder])
            per = [max(_ipsae_dir(pae, idx[binder], idx[t]), _ipsae_dir(pae, idx[t], idx[binder])) for t in tchains]
            row["ipsae"] = round(max(ab, ba), 4)
            row["ipsae_chainmax"] = round(max(per), 4)
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, action="append", help="directory searched recursively for *_model.cif (repeatable)")
    ap.add_argument("--binder", default="D")
    ap.add_argument("--targets", nargs="+", required=True, help="name:CHAIN,CHAIN ... (model files are <design>_<name>_model.cif)")
    ap.add_argument("--predictor", default="af3")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    tmap = {t.split(":")[0]: t.split(":")[1].split(",") for t in a.targets}
    names = sorted(tmap, key=len, reverse=True)
    done = set()
    if os.path.exists(a.out):
        with open(a.out, newline="") as fh0:
            done = {(r["design"], r["target"]) for r in csv.DictReader(fh0)}
    new = not os.path.exists(a.out)
    fh = open(a.out, "a", newline="")
    w = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
    if new:
        w.writeheader()
    n = bad = 0
    for root in a.root:
        for model in sorted(glob.glob(os.path.join(root, "**", "*_model.cif"), recursive=True)):
            stem = os.path.basename(model)[:-len("_model.cif")]
            if "_seed-" in stem:
                continue
            tn = next((t for t in names if stem.endswith("_" + t)), None)
            if tn is None:
                continue
            design = stem[:-(len(tn) + 1)]
            if (design, tn) in done:
                continue
            try:
                r = score_model(model, a.predictor, a.binder, tmap[tn])
            except Exception as e:                                           # a half-written model must not stop the batch
                print("skip", stem, repr(e)[:120])
                r = None
            if r is None:
                bad += 1
                continue
            r.update(design=design, target=tn, model=model)
            w.writerow(r)
            done.add((design, tn))
            n += 1
        fh.flush()
    print("scored %d models, skipped %d" % (n, bad))


if __name__ == "__main__":
    main()

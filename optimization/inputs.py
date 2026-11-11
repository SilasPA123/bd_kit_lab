"""Prediction inputs for AF3 / AlphaFast / ESMFold2. Standard library only.

Layout (same one the toolbox's af3, alphafast and esmfold2 adapters read):
    <root>/<design_id>/<design_id>_<target>.json
Design ids are lower-case on purpose: AF3 lower-cases the job name, and the scorer matches files by <design>_<target>.
A target is a list of entities [{"ids": ["A","B","C"], "sequence": "..."}]; for AF3 an entity keeps its id LIST (a cached target MSA is
matched per entity), for ESMFold2 it is expanded into one chain per id because that script reads a single id per entry.
"""
import json
import os
import re


def design_id(prefix, n):
    return re.sub(r"[^a-z0-9_]", "_", ("%s_%s" % (prefix, n)).lower())


def af3_json(name, entities, binder_chain, binder_seq, seeds=(1,), expand_ids=False):
    seqs = []
    for e in entities:
        ids = e["ids"]
        if expand_ids:
            for i in ids:
                seqs.append({"protein": {"id": i, "sequence": e["sequence"]}})
        else:
            seqs.append({"protein": {"id": ids if len(ids) > 1 else ids[0], "sequence": e["sequence"]}})
    # empty MSA fields are explicit: without them AF3 would search an MSA for a designed sequence that has no homologs
    seqs.append({"protein": {"id": binder_chain, "sequence": binder_seq, "unpairedMsa": "", "pairedMsa": "", "templates": []}})
    return {"name": name, "modelSeeds": list(seeds), "dialect": "alphafold3", "version": 3, "sequences": seqs}


def write_inputs(root, designs, targets, binder_chain, predictor, seeds=(1,)):
    """designs: {design_id: binder_sequence}. targets: [{'name', 'entities'}]. Returns the number of JSON files written."""
    n = 0
    for did, seq in designs.items():
        d = os.path.join(root, did)
        os.makedirs(d, exist_ok=True)
        for t in targets:
            j = af3_json("%s_%s" % (did, t["name"]), t["entities"], binder_chain, seq, seeds, expand_ids=(predictor == "esmfold2"))
            with open(os.path.join(d, "%s_%s.json" % (did, t["name"])), "w", newline="\n") as fh:
                json.dump(j, fh, indent=1)
            n += 1
    return n

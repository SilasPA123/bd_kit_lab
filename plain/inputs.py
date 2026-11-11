"""Build the shared predictor input format (AF3 JSON) from FASTA files.

One layout for af3, alphafast and esmfold2:
    out_dir/<backbone_name>/<backbone_name>_seq<N>.json
"""
import json
import re
from pathlib import Path


def read_fasta(path):
    recs, head, seq = [], None, []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line.startswith(">"):
            if head is not None:
                recs.append((head, "".join(seq)))
            head, seq = line[1:], []
        elif line:
            seq.append(line)
    if head is not None:
        recs.append((head, "".join(seq)))
    return recs


def af3_json(name, chains, seeds=(1,), empty_msa_ids=()):
    """chains: ordered {chain_id: sequence}. empty_msa_ids get explicit empty MSA/template fields."""
    seqs = []
    for cid, s in chains.items():
        prot = {"id": cid, "sequence": s}
        if cid in empty_msa_ids:
            prot.update({"unpairedMsa": "", "pairedMsa": "", "templates": []})
        seqs.append({"protein": prot})
    return {"name": name, "modelSeeds": list(seeds), "sequences": seqs, "dialect": "alphafold3", "version": 3}


def from_mpnn_fasta(fasta, out_dir, design_chains, target_fasta=None, target_chains=None,
                    seeds=(1,), empty_msa_all=False):
    """ProteinMPNN FASTA -> AF3 JSONs. Record 0 (the native input sequence) is discarded.

    A record whose sequence contains '/' has several designed chains, assigned to design_chains in order.
    Records without `global_score=` in the header are still written (bdark's silent drop is not repeated).
    """
    recs = read_fasta(fasta)[1:]
    target = {}
    if target_fasta:
        tids = list(target_chains or [])
        trecs = read_fasta(target_fasta)
        if len(tids) != len(trecs):
            raise SystemExit("--target-chains has %d ids but %s has %d records" % (len(tids), target_fasta, len(trecs)))
        target = {cid: s for cid, (_, s) in zip(tids, trecs)}
    name = clean_name(Path(fasta).stem)      # becomes a directory name and the $N of the af3/alphafast loops
    written = []
    for i, (hdr, seq) in enumerate(recs, 1):
        parts = seq.split("/")
        if len(parts) > len(design_chains):
            raise SystemExit("record %d has %d chains but only %d design chain ids" % (i, len(parts), len(design_chains)))
        clash = sorted(set(design_chains[:len(parts)]) & set(target))
        if clash:
            raise SystemExit("chain id(s) %s are listed as both design and target chains: the design "
                             "sequence would silently replace the target's" % ",".join(clash))
        chains = dict(target)
        chains.update({cid: s for cid, s in zip(design_chains, parts)})
        empty = set(chains) if empty_msa_all else set(design_chains[:len(parts)])
        jname = "%s_seq%d" % (name, i)
        d = Path(out_dir) / name
        d.mkdir(parents=True, exist_ok=True)
        (d / (jname + ".json")).write_text(json.dumps(af3_json(jname, chains, seeds, empty), indent=2))
        written.append(d / (jname + ".json"))
    return written


def clean_name(s):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", s)

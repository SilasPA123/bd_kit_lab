"""In-process backend with a hidden quality landscape. It exists to test the engine (and to demo it) without any cluster.

Quality of a sequence = fraction of its positions that match a hidden 'preferred' residue (+ a per-target offset, so the weakest-link logic
is exercised). Only the positions the engine leaves mutable can move, so the reachable optimum is limited exactly as in a real interface
redesign. ProteinMPNN is imitated by mutating the parent at the mutable positions (more at higher temperature) with a mild bias toward the
preferred residue, so the landscape is improvable but not trivial.
"""
import hashlib
import json
import os
import random

from .base import Backend, COMPLETED, PENDING, FAILED

AAS = "ACDEFGHIKLMNPQRSTVWY"
THREE = {"A": "ALA", "R": "ARG", "N": "ASN", "D": "ASP", "C": "CYS", "Q": "GLN", "E": "GLU", "G": "GLY", "H": "HIS", "I": "ILE", "L": "LEU",
         "K": "LYS", "M": "MET", "F": "PHE", "P": "PRO", "S": "SER", "T": "THR", "W": "TRP", "Y": "TYR", "V": "VAL"}


def preferred(i):
    return AAS[hashlib.md5(("pref%d" % i).encode()).digest()[0] % 20]


def synthetic_complex(path, binder_seq, target_len=40, face=0.5, binder_chain="D"):
    """Two-chain PDB: target A on a line, binder with the first `face` fraction 4 A from it and the rest 25 A away. Residue names carry binder_seq."""
    lines, n = [], 0
    for i in range(target_len):
        n += 1
        lines.append("ATOM  %5d  CA  GLY A%4d    %8.3f%8.3f%8.3f  1.00 80.00           C" % (n, i + 1, i * 1.5, 0.0, 0.0))
    for i, aa in enumerate(binder_seq):
        n += 1
        y = 4.0 if i < int(len(binder_seq) * face) else 25.0
        lines.append("ATOM  %5d  CA  %3s %s%4d    %8.3f%8.3f%8.3f  1.00 80.00           C" % (n, THREE[aa], binder_chain, i + 1, i * 1.5, y, 0.0))
    with open(path, "w", newline="\n") as fh:
        fh.write("\n".join(lines) + "\nEND\n")


class MockBackend(Backend):
    def __init__(self, workdir, dry_run=False, target_offsets=None, wait_polls=0, fail_first_design=False):
        self.dir = os.path.join(workdir, "mock")
        os.makedirs(self.dir, exist_ok=True)
        self.dry_run = dry_run
        self.offsets = target_offsets or {}
        self.wait_polls = wait_polls
        self.fail_first_design = fail_first_design
        self._polls = {}

    def _ticket(self, kind, data):
        if self.dry_run:
            return {"dry": True, "desc": "%s %s" % (kind, data.get("label", ""))}
        tid = "%s_%04d" % (kind, len(os.listdir(self.dir)))
        with open(os.path.join(self.dir, tid + ".json"), "w") as fh:
            json.dump(data, fh)
        return {"kind": kind, "id": tid}

    def _load(self, t):
        with open(os.path.join(self.dir, t["id"] + ".json")) as fh:
            return json.load(fh)

    def quality(self, seq, target):
        q = sum(1 for i, a in enumerate(seq, 1) if a == preferred(i)) / len(seq)
        return max(0.0, min(1.0, q + self.offsets.get(target, 0.0)))

    def submit_design(self, spec):
        from ..structure import read_structure
        with open(spec["fixed_json"]) as fh:
            fixed = set(json.load(fh)[spec["stem"]][spec["chain"]])
        parent = read_structure(spec["pdb"]).sequence(spec["chain"])
        n = len(parent)
        mutable = [i for i in range(1, n + 1) if i not in fixed]
        rng = random.Random(spec["seed"])
        recs = [">native, score=1.0, global_score=1.0\n%s" % parent]
        pmut = 0.1 + 0.7 * spec["temp"]
        for k in range(1, spec["num_seqs"] + 1):
            seq = list(parent)
            for i in mutable:
                if rng.random() < pmut:
                    seq[i - 1] = preferred(i) if rng.random() < 0.3 else rng.choice(AAS)
            seq = "".join(seq)
            gs = round(1.0 + rng.random(), 4)
            rec = 1 - sum(a != b for a, b in zip(seq, parent)) / n
            recs.append(">T=%s, sample=%d, score=%s, global_score=%s, seq_recovery=%.4f\n%s" % (spec["temp"], k, gs, gs, rec, seq))
        first = not any(f.startswith("design_") for f in os.listdir(self.dir))
        return self._ticket("design", dict(label=spec["label"], fasta="\n".join(recs), fail=bool(self.fail_first_design and first)))

    def submit_predict(self, spec):
        res = {}
        for did in spec["designs"]:
            for t in spec["targets"]:
                with open(os.path.join(spec["inputs_dir"], did, "%s_%s.json" % (did, t["name"]))) as fh:
                    res[did + "|" + t["name"]] = json.load(fh)["sequences"][-1]["protein"]["sequence"]
        return self._ticket("predict", dict(label=spec["label"], seqs=res))

    def submit_score(self, spec):
        rows = []
        for pt in spec["predict_tickets"]:
            for key, seq in self._load(pt)["seqs"].items():
                did, tn = key.split("|")
                q = self.quality(seq, tn)
                rows.append(dict(design=did, target=tn, predictor=spec["predictor"], ipsae=round(0.1 + 0.8 * q, 4), pdockq=round(0.1 + 0.6 * q, 4),
                                 iptm=round(0.2 + 0.7 * q, 4), ptm=0.85, pair_iptm=round(0.2 + 0.7 * q, 4), plddt=85.0, iface_plddt=round(60 + 30 * q, 1)))
        return self._ticket("score", dict(label=spec["label"], rows=rows))

    def poll(self, ticket):
        if ticket.get("dry"):
            return COMPLETED
        if self._load(ticket).get("fail"):
            return FAILED
        k = ticket["id"]
        self._polls[k] = self._polls.get(k, 0) + 1
        return COMPLETED if self._polls[k] > self.wait_polls else PENDING

    def fetch_design(self, ticket):
        return self._load(ticket)["fasta"]

    def fetch_scores(self, ticket):
        return self._load(ticket)["rows"]

    def fetch_model(self, predict_ticket, design_id, target, dest):
        seq = self._load(predict_ticket)["seqs"].get(design_id + "|" + target)
        if seq is None:
            return None
        synthetic_complex(dest + ".pdb", seq)
        return dest + ".pdb"

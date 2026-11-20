#!/usr/bin/env python3
"""ProteinMPNN sequences -> the AF3 JSON input layout, on the cluster.

This is the one conversion a design funnel cannot do without: ProteinMPNN writes FASTA, and af3,
alphafast and esmfold2 all read the AF3 JSON format. `launch.py make-inputs` does it on this
computer; a chained run has to do it between two jobs on the cluster, which is what this is for.

The target sequence is read out of the BACKBONE the sequences were designed on, not supplied
separately. That is deliberate: in a funnel the backbone PDB holds both chains (A target, B binder,
as `rfd3_to_pdb.py` writes them), ProteinMPNN only writes the chains it designed, and reading the
target from the same file that produced the sequence keeps the two from ever being paired wrongly.
A separate target FASTA is still accepted for the cases where there is no such file.

    python3 make_af3_inputs.py --fasta-dir <run>/out/seqs --out-dir <run>/inputs/af3_in \\
        --design-chains B --pdb-dir <backbones> --target-chain A

The JSON itself is built by `plain/inputs.py`, the same code the local command uses: on the cluster
`launch.py push` puts a copy of it next to this file as `_inputs.py`, and in the repo it is imported
from `plain.inputs`. One source of truth either way, which matters because the empty-MSA fields on
the designed chain are a requirement of AF3 that nothing warns you about.

Stdlib only.
"""
import argparse
import json
import os
import sys
from pathlib import Path

try:                                             # on the cluster: scripts/_inputs.py, put by `push`
    from _inputs import af3_json, clean_name, read_fasta
except ImportError:                              # in the repo: the module itself
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from plain.inputs import af3_json, clean_name, read_fasta

THREE_TO_ONE = {
    "ALA": "A", "ARG": "R", "ASN": "N", "ASP": "D", "CYS": "C", "GLN": "Q", "GLU": "E",
    "GLY": "G", "HIS": "H", "ILE": "I", "LEU": "L", "LYS": "K", "MET": "M", "PHE": "F",
    "PRO": "P", "SER": "S", "THR": "T", "TRP": "W", "TYR": "Y", "VAL": "V", "MSE": "M",
}


def pdb_chain_sequence(path, chain):
    """The one-letter sequence of `chain` in a PDB file, in the order the file lists it.

    Returns (sequence, gaps) where `gaps` is the number of breaks in the residue numbering. A gap
    means the structure is missing residues, and the sequence read here then skips them: fine for a
    designed backbone, worth reporting for anything that came out of the PDB.
    """
    seq, seen, nums = [], set(), []
    for line in Path(path).read_text(errors="replace").splitlines():
        if not line.startswith(("ATOM  ", "HETATM")):
            continue
        if line[21:22].strip() != chain:
            continue
        key = line[22:27]                        # resSeq + iCode, the columns that identify a residue
        if key in seen:
            continue
        seen.add(key)
        one = THREE_TO_ONE.get(line[17:20].strip().upper())
        if one is None:
            continue                             # a ligand or a modified residue: not part of the chain
        seq.append(one)
        try:
            nums.append(int(line[22:26]))
        except ValueError:
            pass
    gaps = sum(1 for a, b in zip(nums, nums[1:]) if b - a > 1)
    return "".join(seq), gaps


def _target_for(fasta, pdb_dir, target_chain):
    """The target sequence that belongs to this FASTA, from the backbone of the same name."""
    stem = Path(fasta).stem
    for cand in (Path(pdb_dir) / (stem + ".pdb"), Path(pdb_dir) / (stem + ".PDB")):
        if cand.is_file():
            seq, gaps = pdb_chain_sequence(cand, target_chain)
            if not seq:
                raise SystemExit("%s has no chain %s, so there is no target sequence to pair with %s"
                                 % (cand, target_chain, Path(fasta).name))
            if gaps:
                print("  note: %s chain %s has %d gap(s) in its numbering; the sequence read here "
                      "skips the missing residues" % (cand.name, target_chain, gaps))
            return seq
    raise SystemExit("no %s.pdb in %s: the target sequence is read from the backbone the sequences "
                     "were designed on" % (stem, pdb_dir))


def build(fasta_dir, out_dir, design_chains, pdb_dir=None, target_chain="A", target_seq=None,
          seeds=(1,), empty_msa_all=False, pattern="*.fa,*.fasta"):
    """Every FASTA in `fasta_dir` -> <out_dir>/<name>/<name>_seq<N>.json. Returns the file count."""
    files = []
    for pat in [p.strip() for p in pattern.split(",") if p.strip()]:
        files += sorted(Path(fasta_dir).glob(pat))
    files = sorted(set(files))
    if not files:
        raise SystemExit("no sequence files under %s (patterns: %s)" % (fasta_dir, pattern))
    written = 0
    for fa in files:
        target = target_seq
        if target is None and pdb_dir:
            target = _target_for(fa, pdb_dir, target_chain)
        # Record 0 of a ProteinMPNN FASTA is the native sequence of the input, not a design.
        recs = read_fasta(fa)[1:]
        if not recs:
            print("  skip %s: no designed sequences in it" % fa.name)
            continue
        name = clean_name(fa.stem)
        d = Path(out_dir) / name
        d.mkdir(parents=True, exist_ok=True)
        for i, (_hdr, seq) in enumerate(recs, 1):
            parts = seq.split("/")
            if len(parts) > len(design_chains):
                raise SystemExit("%s record %d has %d chains but only %d design chain ids were given"
                                 % (fa.name, i, len(parts), len(design_chains)))
            chains = {}
            if target:
                chains[target_chain] = target
            for cid, s in zip(design_chains, parts):
                if cid == target_chain:
                    raise SystemExit("chain %s is listed as both the target and a design chain: the "
                                     "design sequence would silently replace the target's" % cid)
                chains[cid] = s
            empty = set(chains) if empty_msa_all else set(design_chains[:len(parts)])
            jname = "%s_seq%d" % (name, i)
            (d / (jname + ".json")).write_text(
                json.dumps(af3_json(jname, chains, seeds, empty), indent=2))
            written += 1
    return written


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fasta-dir", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--design-chains", default="B", help="comma-separated, in the order ProteinMPNN wrote them")
    ap.add_argument("--pdb-dir", help="backbones the sequences were designed on; the target is read from these")
    ap.add_argument("--target-chain", default="A")
    ap.add_argument("--target-fasta", help="one sequence, used instead of reading it from the backbone")
    ap.add_argument("--target-pdb", help="ONE structure whose target chain every design is folded "
                                         "against, instead of the per-design backbone. This is how a "
                                         "dual-target chain folds the same sequences against a SECOND "
                                         "target, which has no backbone of its own in this run.")
    ap.add_argument("--seeds", default="1")
    ap.add_argument("--empty-msa-all", action="store_true")
    ap.add_argument("--pattern", default="*.fa,*.fasta")
    a = ap.parse_args()
    target_seq = None
    if a.target_pdb and a.target_fasta:
        sys.exit("give --target-pdb or --target-fasta, not both: they are two ways to name the same "
                 "one target sequence and there is no rule for which should win")
    if a.target_pdb:
        target_seq, gaps = pdb_chain_sequence(a.target_pdb, a.target_chain)
        if not target_seq:
            sys.exit("%s has no chain %s, so there is no target sequence to fold against"
                     % (a.target_pdb, a.target_chain))
        if gaps:
            print("  note: %s chain %s has %d gap(s) in its numbering; the sequence read here skips "
                  "the missing residues" % (a.target_pdb, a.target_chain, gaps))
    if a.target_fasta:
        recs = read_fasta(a.target_fasta)
        if len(recs) != 1:
            sys.exit("--target-fasta must hold exactly one sequence, %s has %d" % (a.target_fasta, len(recs)))
        target_seq = recs[0][1]
    n = build(a.fasta_dir, a.out_dir, [c.strip() for c in a.design_chains.split(",") if c.strip()],
              pdb_dir=a.pdb_dir, target_chain=a.target_chain, target_seq=target_seq,
              seeds=tuple(int(s) for s in a.seeds.split(",") if s.strip()),
              empty_msa_all=a.empty_msa_all, pattern=a.pattern)
    print("wrote %d AF3 inputs -> %s" % (n, a.out_dir))
    if n == 0:
        sys.exit("nothing to predict: no designed sequences were found under %s" % a.fasta_dir)
    print("input layout: %s/<name>/<name>_seq<N>.json" % os.path.basename(a.out_dir.rstrip("/")))


if __name__ == "__main__":
    main()

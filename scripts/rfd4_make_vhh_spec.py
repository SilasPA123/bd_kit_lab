#!/usr/bin/env python3
"""Write an RFD4-Proteina VHH (nanobody) condition spec: a fixed target + a VHH framework whose three CDRs are expandable segments.

Local or on a node (needs biotite, PyYAML not required). Mirrors the shipped examples/antibody_design inputs (target chains, framework chain H,
CATH 2.60.40 on H, hotspots on the target) but through the documented YAML route instead of hand-written annotated CIFs.

    python rfd4_make_vhh_spec.py --target g12d_complex.pdb --framework 3EAK.cif --fw-chain A \
        --hotspots C6,A114,A70,A155 --name vhh_A --out-dir pmhc/rfd4_vhh/armA

Residue numbers are the ORIGINAL numbering of the inputs (for a PDB: its own residue numbers). The CDR boundaries of the framework come from
--cdrs "26-36,54-61,100-117" (default: the 3EAK / NbBCII10 humanised VHH, 1-based residue numbers of chain A). Verify them for any other framework.
UNVERIFIED against the RFD4 validator: the first live check is `prevalidate_inputs=true` on a node (see pmhc/RFANTIBODY_STUDY.md).
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rfd4_make_spec import parse_hotspots, pdb_residues, pdb_segments  # noqa: E402

DEFAULT_CDRS = "26-36,54-61,100-117"      # 3EAK chain A: CDR1 GGSEYSYSTFS, CDR2 IASMGGLT, CDR3 AAVRGYFMRLPSSHNFRY
DEFAULT_LENS = "7-13,6-10,6-20"          # CDR1,2,3 length ranges to sample (shipped README does not state its own; editable)


def rng(s):
    a, b = s.split("-")
    return int(a), int(b)


def write_target_cif(pdb, out):
    import biotite.structure.io.pdb as pdbio
    import biotite.structure.io.pdbx as pdbx
    arr = pdbio.PDBFile.read(str(pdb)).get_structure(model=1, include_bonds=True)
    cif = pdbx.CIFFile()
    pdbx.set_structure(cif, arr, data_block="target")
    cif.write(str(out))


def write_framework_cif(src, chain, out):
    """Chain `chain` of the framework structure, relabelled H, protein only, first model."""
    import biotite.structure as bs
    import biotite.structure.io.pdbx as pdbx
    cif = pdbx.CIFFile.read(str(src))
    arr = pdbx.get_structure(cif, model=1, include_bonds=True)
    arr = arr[(arr.chain_id == chain) & bs.filter_amino_acids(arr)]
    arr.chain_id[:] = "H"
    out_cif = pdbx.CIFFile()
    pdbx.set_structure(out_cif, arr, data_block="framework")
    out_cif.write(str(out))
    return sorted(set(int(r) for r in arr.res_id))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--target", required=True, help="pMHC PDB with chains A (HLA), B (b2m), C (peptide)")
    ap.add_argument("--target-chains", default="ABC")
    ap.add_argument("--framework", required=True, help="VHH structure (mmCIF)")
    ap.add_argument("--fw-chain", default="A")
    ap.add_argument("--cdrs", default=DEFAULT_CDRS, help="CDR1,CDR2,CDR3 residue ranges in the framework numbering")
    ap.add_argument("--cdr-lens", default=DEFAULT_LENS, help="length range sampled for each CDR")
    ap.add_argument("--hotspots", required=True, help="e.g. C6,A114,A70,A155 (PDB numbering of the target)")
    ap.add_argument("--name", default="vhh")
    ap.add_argument("--cath", default="2.60.40", help="CATH label put on the whole VHH chain ('' to omit)")
    ap.add_argument("--out-dir", required=True)
    a = ap.parse_args()

    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    tcif, fcif = out / "target.cif", out / "framework.cif"
    write_target_cif(a.target, tcif)
    fw_res = write_framework_cif(a.framework, a.fw_chain, fcif)

    # target: every continuous run of every chain stays a chain of its own (the validator rejects chain breaks)
    tcontig, tsel = [], []
    for ch in a.target_chains:
        segs = pdb_segments(a.target, ch)
        if len(segs) > 1:
            sys.exit("chain %s has %d continuous runs %s; split or crop it first" % (ch, len(segs), [(s[0], s[-1]) for s in segs]))
        tcontig.append("%s%d-%d" % (ch, segs[0][0], segs[0][-1]))
        tsel.append(ch)

    cdrs = [rng(x) for x in a.cdrs.split(",")]
    lens = a.cdr_lens.split(",")
    if len(cdrs) != 3 or len(lens) != 3:
        sys.exit("--cdrs and --cdr-lens need three entries each")
    lo, hi = fw_res[0], fw_res[-1]
    fr = [(lo, cdrs[0][0] - 1), (cdrs[0][1] + 1, cdrs[1][0] - 1), (cdrs[1][1] + 1, cdrs[2][0] - 1), (cdrs[2][1] + 1, hi)]
    vh = "H%d-%d, E1:%s, H%d-%d, E2:%s, H%d-%d, E3:%s, H%d-%d" % (
        fr[0][0], fr[0][1], lens[0], fr[1][0], fr[1][1], lens[1], fr[2][0], fr[2][1], lens[2], fr[3][0], fr[3][1])
    contig = ", /0, ".join(tcontig + [vh])
    fr_ids = ", ".join(str(r) for x, y in fr for r in range(x, y + 1))

    names = {}
    for ch in a.target_chains:
        names[ch] = pdb_residues(a.target, ch)
    hot = []
    for ch, n in parse_hotspots(a.hotspots):
        if n not in names.get(ch, {}):
            sys.exit("hotspot %s%d is not in the target" % (ch, n))
        gly = names[ch][n] == "GLY"
        hot.append("{select: \"sel('%s/*/%d')%s\"}" % (ch, n, "" if gly else " and not is_protein_backbone"))

    L = [
        "%s:" % a.name,
        "  input: [%s, %s]" % (tcif.name, fcif.name),
        '  contig: "%s"' % contig,
        "  conditions:",
        # target: internal geometry + sequence fixed (group 1); framework: its own rigid group (group 2), free to move vs the target
        "    C_CRDGRP: {1: [%s], 2: [{select: \"sel('H/*/[%s]/[N,CA,C,O]')\"}]}" % (
            ", ".join("{select: \"sel('%s/*/*/[N,CA,C,O]')\"}" % c for c in tsel), fr_ids),
        "    C_SEQ: {true: [%s, {select: \"sel('H/*/[%s]')\"}]}" % (
            ", ".join("{select: \"sel('%s')\"}" % c for c in tsel), fr_ids),
        "    C_HOT: {true: [%s]}" % ", ".join(hot),
    ]
    if a.cath:
        L.append("    C_CATH: {\"%s\": [{select: \"sel('H')\"}]}" % a.cath)
    spec = out / (a.name + ".yaml")
    spec.write_text("\n".join(L) + "\n")
    print("wrote", spec)
    print("contig:", contig)
    print("framework FR segments:", fr, "CDR lengths:", lens)
    print("hotspots:", a.hotspots)
    return 0


if __name__ == "__main__":
    sys.exit(main())

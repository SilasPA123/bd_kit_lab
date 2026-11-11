"""Sequence-side helpers: ProteinMPNN I/O, constraints, de-duplication, diversity, parent choice. Standard library only."""
import re


def mpnn_fixed_positions(stem, chain, length, mutable):
    """fixed_positions_jsonl content. ProteinMPNN reads this as 1-based indices INTO THE CHAIN and keys it by the PDB file stem."""
    mut = set(mutable)
    return {stem: {chain: [i for i in range(1, length + 1) if i not in mut]}}


def parse_mpnn_fasta(text):
    """-> [(seq, meta)] with record 0 (the native input) dropped. meta: sample, score, global_score, seq_recovery (floats or None)."""
    recs, head, seq = [], None, []
    for line in text.replace("\r\n", "\n").splitlines():
        line = line.strip()
        if line.startswith(">"):
            if head is not None:
                recs.append((head, "".join(seq)))
            head, seq = line[1:], []
        elif line:
            seq.append(line)
    if head is not None:
        recs.append((head, "".join(seq)))
    out = []
    for h, s in recs[1:]:
        meta = {}
        for k in ("sample", "score", "global_score", "seq_recovery"):
            m = re.search(r"\b%s=([-\d.]+)" % k, h)
            meta[k] = float(m.group(1)) if m else None
        out.append((s.split("/")[0], meta))
    return out


def hamming(a, b):
    return sum(1 for x, y in zip(a, b) if x != y) + abs(len(a) - len(b))


def longest_run(s):
    best = cur = 1
    for i in range(1, len(s)):
        cur = cur + 1 if s[i] == s[i - 1] else 1
        best = max(best, cur)
    return best if s else 0


def check(seq, parent_seq, mutable, c, sel):
    """Return None when the candidate is acceptable, else the reason it was rejected.

    Every composition limit is "no worse than the parent": a limit the parent already breaks (say, a Cys it carries at a fixed position)
    does not reject every child; it only rejects children that go further past the limit than the parent did.
    """
    if len(seq) != len(parent_seq) or not re.fullmatch("[ACDEFGHIKLMNPQRSTVWY]+", seq):
        return "alphabet/length"
    ch = [i for i in range(len(seq)) if seq[i] != parent_seq[i]]
    if any(i + 1 not in mutable for i in ch):
        return "changed a fixed position"
    if len(ch) < sel.get("min_changes", 1):
        return "identical to parent"
    if len(ch) / len(seq) > sel.get("max_change_frac", 0.5):
        return "too many changes"
    if c.get("forbid") and any(seq[i] in c["forbid"] for i in ch):
        return "forbidden residue"
    if c.get("max_ala_frac") is not None and seq.count("A") / len(seq) > max(c["max_ala_frac"], parent_seq.count("A") / len(seq)):
        return "alanine"
    if c.get("max_run") and longest_run(seq) > max(c["max_run"], longest_run(parent_seq)):
        return "homopolymer run"
    his, phis = seq.count("H"), parent_seq.count("H")
    if his < min(c.get("min_his", 0), phis) or (c.get("max_his") is not None and his > max(c["max_his"], phis)):
        return "histidine count"
    return None


def pick(cands, k, min_hamming=1):
    """cands: [dict(seq, rank, ...)] sorted by the caller. Greedy: take the best, skip near-duplicates (< min_hamming apart) of already
    chosen sequences, then top up from the skipped ones so the budget is used."""
    chosen, skipped = [], []
    for c in cands:
        if len(chosen) >= k:
            break
        if all(hamming(c["seq"], x["seq"]) >= min_hamming for x in chosen):
            chosen.append(c)
        else:
            skipped.append(c)
    for c in skipped:
        if len(chosen) >= k:
            break
        chosen.append(c)
    return chosen


def choose_parents(designs, n, min_hamming):
    """Top-n by rank key with sequences at least min_hamming apart (so the next round explores different neighbourhoods).
    Falls back to plain top-n when diversity cannot be met. `designs` values must carry 'seq' and a rank in 'rank'."""
    from .objective import rank_key
    pool = sorted([d for d in designs.values() if d.get("objective") is not None], key=rank_key, reverse=True)
    picked = []
    for d in pool:
        if len(picked) >= n:
            break
        if all(hamming(d["seq"], p["seq"]) >= min_hamming for p in picked):
            picked.append(d)
    for d in pool:
        if len(picked) >= n:
            break
        if d not in picked:
            picked.append(d)
    return picked

"""FASTA -> name,sequence CSV for the novelty scorer. Runs on the node.

usage: fasta_to_csv.py designs.fasta out.csv
One record per design, header up to the first whitespace becomes the name. Multi-chain separators ('/' or ':') are
refused rather than silently joined: the novelty scorer is single-chain only, so pass the binder sequence alone.
"""
import csv
import re
import sys

recs, name, seq = [], None, []
for line in open(sys.argv[1]):
    line = line.strip()
    if line.startswith(">"):
        if name is not None:
            recs.append((name, "".join(seq)))
        name, seq = re.sub(r"[^A-Za-z0-9_.-]", "_", line[1:].split()[0]), []
    elif line:
        seq.append(line)
if name is not None:
    recs.append((name, "".join(seq)))
names = [n for n, _ in recs]
if len(set(names)) != len(names):
    sys.exit("duplicate design names in %s" % sys.argv[1])
bad = [n for n, s in recs if not re.fullmatch("[A-Za-z]+", s)]
if bad:
    sys.exit("non-letter characters (chain separators?) in: %s" % ", ".join(bad[:5]))
with open(sys.argv[2], "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["name", "sequence"])
    w.writerows(recs)
print("wrote %d designs to %s" % (len(recs), sys.argv[2]))

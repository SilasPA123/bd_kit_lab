#!/usr/bin/env python3
"""Write cluster_profile.json for ONE user from lab_profile.json. Stdlib only. Touches nothing but local files.

    python setup_profile.py --netid abc12 --workdir /hpc/group/<lab>/<netid>/plain
    python setup_profile.py --netid abc12 --workdir /hpc/home/abc12/plain --key ~/.ssh/id_ed25519

--workdir is a directory YOU can write to on the cluster, with room for run outputs (a few GB at least).
The toolbox creates plain_runs/, plain_bin/, msa_cache/ and PipelinePlain/ inside it. This script does not
connect to the cluster; CLAUDE_SETUP_PROMPT.md checks the directory over ssh before and after.
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NETID = re.compile(r"^[a-z][a-z0-9]{1,15}$")
PATH_OK = re.compile(r"^/[A-Za-z0-9._/@+-]+$")          # no spaces or shell metacharacters: these paths go into sbatch scripts


def write_profile(netid, workdir, key, out):
    """Fill the template for one user and write it. Shared by the CLI below and by setup.py, so the
    wizard cannot drift from the documented command. Local only: nothing here touches the cluster."""
    text = (ROOT / "lab_profile.json").read_text(encoding="utf-8").replace(
        "__NETID__", netid).replace("__WORKDIR__", workdir.rstrip("/"))
    prof = json.loads(text)
    prof.pop("_readme", None)
    prof["ssh"]["key_path"] = key
    left = re.findall(r"__[A-Z]+__", json.dumps(prof))
    if left:
        sys.exit("unfilled placeholders remain: %s" % sorted(set(left)))
    Path(out).write_text(json.dumps(prof, indent=2) + "\n", encoding="utf-8")
    return prof


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--netid", required=True, help="your Duke NetID (lower case)")
    ap.add_argument("--workdir", required=True, help="absolute cluster path you can write to")
    ap.add_argument("--key", default="~/.ssh/id_ed25519", help="private key used for ssh (default %(default)s)")
    ap.add_argument("--out", default=str(ROOT / "cluster_profile.json"))
    ap.add_argument("--force", action="store_true", help="overwrite an existing profile")
    a = ap.parse_args()
    if not NETID.match(a.netid):
        sys.exit("netid looks wrong: %r (expected lower-case letters and digits, e.g. abc12)" % a.netid)
    work = a.workdir.rstrip("/")
    if not PATH_OK.match(work):
        sys.exit("--workdir must be an absolute path with only letters, digits and . _ / @ + - (got %r)" % a.workdir)
    out = Path(a.out)
    if out.exists() and not a.force:
        sys.exit("%s already exists; re-run with --force to overwrite it" % out)
    prof = write_profile(a.netid, work, a.key, out)
    print("wrote %s" % out)
    print("user=%s  runs=%s  scratch=%s" % (prof["ssh"]["user"], prof["runs"]["base_dir"], prof["runs"]["scratch_dir"]))
    print("next: python plain_api.py health      (read-only check of what YOU can use)")


if __name__ == "__main__":
    main()

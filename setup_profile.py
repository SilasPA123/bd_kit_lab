#!/usr/bin/env python3
"""Write cluster_profile.json for ONE user from site_profile.json. Stdlib only. Local files only.

    python setup_profile.py --netid abc12 --workdir /hpc/group/<lab>/<netid>/plain
    python setup_profile.py --netid abc12 --workdir /hpc/home/abc12/plain --key ~/.ssh/id_ed25519

--workdir is a directory YOU can write to on the cluster, with room for run outputs (a few GB at
least). The toolbox creates plain_runs/, plain_bin/, msa_cache/ and bd_kit/ inside it. This script
does not connect to the cluster; CLAUDE_SETUP_PROMPT.md checks the directory over ssh around it.

The filling and the validation live in `plain/profile.py`, so every pipeline that vendors the
package gets the same rules. This file is only the command line.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plain.profile import ProfileError, write_profile   # noqa: E402

ROOT = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--netid", required=True, help="your Duke NetID (lower case)")
    ap.add_argument("--workdir", required=True, help="absolute cluster path you can write to")
    ap.add_argument("--repo-dir", metavar="NAME",
                    help="this pipeline's own directory name on the cluster (default: the name of "
                         "the folder the profile is written into, which is the convention since "
                         "2026-11-22: one name in the folder, the repo and the cluster dir)")
    ap.add_argument("--key", default="~/.ssh/id_ed25519",
                    help="private key used for ssh (default %(default)s)")
    ap.add_argument("--out", default=str(ROOT / "cluster_profile.json"))
    ap.add_argument("--force", action="store_true", help="overwrite an existing profile")
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists() and not a.force:
        sys.exit("%s already exists; re-run with --force to overwrite it" % out)
    try:
        prof = write_profile(a.netid, a.workdir, a.key, out, repo=a.repo_dir)
    except ProfileError as e:
        sys.exit(str(e))
    print("wrote %s" % out)
    print("user=%s  runs=%s  scratch=%s"
          % (prof["ssh"]["user"], prof["runs"]["base_dir"], prof["runs"]["scratch_dir"]))
    print("next: python plain_api.py health      (read-only check of what YOU can use)")


if __name__ == "__main__":
    main()

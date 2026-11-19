"""What a run produced, and getting it here. Stdlib only.

Step 6 of docs/GUI_SPEC.md. Listing is read-only (one `find` through the read-only transport).
Fetching reads on the cluster and writes only on THIS machine, through a `Fetcher` seam so no test
can reach scp.

Two things it refuses, and both matter more than they look:

- A path that is not in the listing of that run. The page sends paths back, and "download this path"
  would otherwise read any file the account can read. Every requested path is matched against the
  listing the server itself produced, under that run's `out/`.
- A download bigger than `MAX_FETCH_BYTES` without an explicit `allow_big`. A design run's `out/` is
  routinely gigabytes, and a GUI that silently starts copying all of it over a home connection is a
  GUI nobody uses twice.
"""
import os
import posixpath
import shlex
from pathlib import Path

from . import api

MAX_FETCH_BYTES = 200 * 1024 * 1024            # 200 MB in one fetch unless the user says otherwise
MAX_LISTED = 4000                              # a run with more files than this is listed truncated

_STRUCTURE = (".pdb", ".cif", ".mmcif", ".ent", ".pdb1", ".cif.gz", ".pdb.gz")
_SEQUENCE = (".fa", ".fasta", ".fas", ".a3m", ".seq")
_METRICS = (".json", ".csv", ".tsv")
_LOG = (".log", ".err", ".out", ".txt")


def classify(path):
    """What a file is, for the page's filter. Suffix only: opening every file would cost a round trip
    each, and the point of this is one call."""
    low = path.lower()
    for group, kinds in (("structure", _STRUCTURE), ("sequence", _SEQUENCE),
                         ("metrics", _METRICS), ("log", _LOG)):
        if low.endswith(kinds):
            return group
    return "other"


def list_script(out_dir, limit=MAX_LISTED):
    """`find` with an explicit delimiter. Size and mtime come from -printf, which is one call for the
    whole tree; `ls -l` per directory would be one per directory and would also need parsing."""
    q = shlex.quote(out_dir)
    return ('if [ ! -d %s ]; then echo "NODIR"; else\n'
            '  find %s -type f -printf "F|%%s|%%T@|%%p\\n" 2>/dev/null | head -n %d\n'
            '  find %s -type f 2>/dev/null | wc -l | sed "s/^/N|/"\n'
            'fi\n') % (q, q, int(limit), q)


def parse_listing(text, out_dir):
    files, total = [], None
    for line in (text or "").splitlines():
        f = line.split("|", 3)
        if f[0] == "F" and len(f) == 4:
            rel = posixpath.relpath(f[3], out_dir)
            files.append({"path": rel, "remote": f[3], "bytes": int(f[1]) if f[1].isdigit() else 0,
                          "mtime": float(f[2]) if f[2].replace(".", "").isdigit() else 0.0,
                          "kind": classify(rel)})
        elif f[0] == "N" and len(f) >= 2 and f[1].strip().isdigit():
            total = int(f[1].strip())
    files.sort(key=lambda x: x["path"])
    return files, total


def listing(prof, transport, run_id, limit=MAX_LISTED):
    """Every file under a run's `out/`, with sizes. Read-only, one call."""
    out_dir = api._run_dir(prof, run_id) + "/out"
    r = transport.run("bash -s", stdin=list_script(out_dir, limit))
    if r.returncode != 0:
        raise api.ApiError("cluster_unreachable", "could not list the outputs: %s"
                           % (r.stderr or r.stdout).strip()[:200],
                           "check ssh key and network, then run `python launch.py doctor`")
    if r.stdout.startswith("NODIR"):
        return {"run_id": run_id, "out_dir": out_dir, "files": [], "total_bytes": 0,
                "n_files": 0, "truncated": False, "exists": False}
    files, total = parse_listing(r.stdout, out_dir)
    return {"run_id": run_id, "out_dir": out_dir, "files": files,
            "total_bytes": sum(f["bytes"] for f in files), "n_files": total if total is not None else len(files),
            "truncated": bool(total and total > len(files)), "exists": True}


# ------------------------------------------------------------------ fetching
class Fetcher(object):
    def get(self, remote, local):
        raise NotImplementedError


class SshFetcher(Fetcher):
    def __init__(self, prof):
        self.prof = prof

    def get(self, remote, local):
        from . import core
        r = core.scp_down(self.prof, remote, local)
        if r.returncode:
            raise api.ApiError("fetch_failed", "could not download %s: %s"
                               % (posixpath.basename(remote), (r.stderr or "").strip()[:200]))


class FakeFetcher(Fetcher):
    """Test double: writes a marker locally so the caller's bookkeeping is still exercised."""

    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def get(self, remote, local):
        self.calls.append((remote, str(local)))
        if self.fail:
            raise api.ApiError("fetch_failed", "no")
        with open(local, "w", encoding="utf-8") as fh:
            fh.write("fetched %s\n" % remote)


def local_dir(run_id, base=None):
    """Where a run's downloads land. `base` exists so a test can be given a temporary folder: the
    default is the kit's own `outputs/`, and a test run filling it with invented downloads is the
    same mistake as a test run writing the audit log."""
    from . import core
    return (Path(base) if base else core.ROOT / "outputs") / run_id


def plan_fetch(known, paths, allow_big=False, limit=MAX_FETCH_BYTES):
    """Decide what will be downloaded, before anything is. Returns (chosen, total_bytes).

    `known` is the listing this server produced. A path that is not in it is refused rather than
    passed to scp: the page sends these back, and an unchecked path is a request to read any file
    this account can read.
    """
    index = {f["path"]: f for f in known}
    chosen, missing = [], []
    for p in paths or []:
        f = index.get(p)
        (chosen if f else missing).append(f or p)
    if missing:
        raise api.ApiError("unknown_path", "not in this run's outputs: %s" % ", ".join(str(m) for m in missing[:5]),
                           "refresh the output list; only files it shows can be downloaded")
    if not chosen:
        raise api.ApiError("nothing_chosen", "no file was selected")
    total = sum(f["bytes"] for f in chosen)
    if total > limit and not allow_big:
        raise api.ApiError("too_big", "that is %.1f MB, over the %.0f MB this asks about first"
                           % (total / 1048576.0, limit / 1048576.0),
                           "select fewer files, or confirm the big download")
    return chosen, total


def fetch(prof, run_id, known, paths, fetcher, allow_big=False, dest=None):
    """Download the chosen files into `outputs/<run_id>/`, keeping their layout under `out/`."""
    chosen, total = plan_fetch(known, paths, allow_big=allow_big)
    base = dest or local_dir(run_id)
    got, failed = [], []
    for f in chosen:
        target = os.path.join(str(base), *f["path"].split("/"))
        # Defence in depth: a listing is produced by this server, but a path that climbs out of the
        # destination must never be written, whatever produced it.
        if os.path.relpath(target, str(base)).startswith(".."):
            failed.append({"path": f["path"], "error": "that path would land outside the run folder"})
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        try:
            fetcher.get(f["remote"], target)
        except api.ApiError as exc:
            failed.append({"path": f["path"], "error": exc.message})
            continue
        got.append({"path": f["path"], "local": target, "bytes": f["bytes"], "kind": f["kind"]})
    return {"run_id": run_id, "dir": str(base), "fetched": got, "failed": failed,
            "bytes": sum(g["bytes"] for g in got), "requested_bytes": total}

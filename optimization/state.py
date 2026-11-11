"""Campaign state on disk: one JSON, written atomically, plus a lock so two sittings cannot advance it at once. Stdlib only."""
import json
import os
import time

LOCK_STALE_S = 1800


def path(workdir):
    return os.path.join(workdir, "state.json")


def load(workdir):
    with open(path(workdir), encoding="utf-8") as fh:
        return json.load(fh)


def save(workdir, st):
    tmp = path(workdir) + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(st, fh, indent=1)
    os.replace(tmp, path(workdir))                     # atomic on POSIX and Windows


class Lock:
    """Directory-level lock file. A lock older than LOCK_STALE_S is treated as left behind by a crashed sitting."""

    def __init__(self, workdir, force=False):
        self.p = os.path.join(workdir, "state.lock")
        self.force = force

    def __enter__(self):
        if os.path.exists(self.p) and not self.force:
            age = time.time() - os.path.getmtime(self.p)
            if age < LOCK_STALE_S:
                raise RuntimeError("another sitting holds %s (%.0f s old); use --force-unlock if it is dead" % (self.p, age))
        with open(self.p, "w") as fh:
            fh.write(str(os.getpid()))
        return self

    def __exit__(self, *a):
        try:
            os.remove(self.p)
        except OSError:
            pass

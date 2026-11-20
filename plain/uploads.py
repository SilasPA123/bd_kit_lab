"""Staging a file the person picked in the browser, so a file parameter can be filled by choosing.

Why this exists: every file parameter in the schema (`upload=True`) is a path on the machine running
the console, and `core.prepare_files` scp's it to the cluster at submit time. That is fine when the
console runs where the files are, and useless when the person has the PDB in Downloads and no idea
what its full path is. The page had a pill labelled "upload" next to the text box, which reads as a
button, is a `<span>`, and does nothing: that is what this module fixes.

It never touches the cluster. A picked file is copied into a staging directory inside the kit, and
the path of the copy is what goes into the form, so the submit path afterwards is byte for byte the
one that was already there.

Three rules, each because the alternative is a real hole:

- The name is rebuilt from scratch, never trusted. A browser can send any string, including
  `../../.ssh/config` or a Windows device name, and the saved file has to land in the staging
  directory whatever was sent.
- The size limit is applied while reading, not after. Reading first and checking later means a
  10 GB body is already in memory before anyone objects.
- The staging directory is a parameter with no default here. The kit's rule: anything that writes
  inside the kit is handed its own directory, so a test cannot scribble in the real one.
"""
import re
import time
import unicodedata
from pathlib import Path

#: 64 MB. A target PDB or CIF is a few hundred KB, an AF3 MSA JSON can be a few MB, and a
#: multi-model CIF a few tens. Anything larger is a mistake or a dataset, and a dataset belongs on
#: the cluster already, where a remote absolute path in the same field works without any upload.
LIMIT = 64 * 1024 * 1024

#: Everything else becomes "_". Deliberately narrower than the filesystem allows: this set cannot
#: express a path separator, a drive letter, a device name, or anything a shell would reinterpret.
_KEEP = re.compile(r"[^A-Za-z0-9._-]+")
_WINDOWS_DEVICES = {"con", "prn", "aux", "nul", "clock$"} | \
                   {"%s%d" % (p, i) for p in ("com", "lpt") for i in range(1, 10)}


class TooBig(Exception):
    """The body passed LIMIT. Raised while reading, so nothing bigger is ever held."""


def safe_name(raw, fallback="picked"):
    """A filename that cannot escape the directory it is joined to.

    `Path(raw).name` alone is not enough. It drops `../` on POSIX, but on Windows a name that arrives
    as `..\\x` keeps its backslash when the server runs on POSIX, and `PureWindowsPath` is not what
    `Path` resolves to there. So the separators are stripped by hand, before any Path call, and what
    survives is filtered down to one conservative character class.
    """
    s = unicodedata.normalize("NFKD", str(raw or "")).encode("ascii", "ignore").decode("ascii")
    s = s.replace("\\", "/").split("/")[-1]           # by hand: not Path, which is OS-dependent
    s = _KEEP.sub("_", s).strip("._-")
    if not s or s.lower() in _WINDOWS_DEVICES or s.split(".")[0].lower() in _WINDOWS_DEVICES:
        s = fallback
    # Keep the extension, which is what tells a tool what it was given, and trim the stem instead.
    stem, dot, ext = s.rpartition(".")
    if dot and len(ext) <= 12:
        s = (stem[:80] or fallback) + "." + ext
    else:
        s = s[:80]
    return s


def save(chunks, name, dest, limit=LIMIT):
    """Write `chunks` (an iterable of bytes) into `dest` under a safe, unique name.

    Returns {"path", "name", "bytes"}. `path` is absolute and is what the form field should hold:
    the same kind of local path somebody would have typed, so nothing downstream changes.
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    base = safe_name(name)
    # A timestamp rather than overwriting: a run already planned against the first copy must not
    # change meaning underneath it. The timestamp alone is NOT enough, which a test caught: it has
    # one-second resolution, so two picks in the same second collided and the second won, silently.
    # So the file is created exclusively and a counter is added until one succeeds, which also
    # settles the race between two requests arriving together.
    stem, dot, ext = base.rpartition(".")
    if not dot:
        stem, ext = base, ""
    stamp = time.strftime("%Y%m%d_%H%M%S")
    fh = None
    for i in range(1, 1000):
        suffix = "" if i == 1 else "-%d" % i
        target = dest / ("%s_%s%s%s%s" % (stamp, stem, suffix, "." if ext else "", ext))
        try:
            fh = open(target, "xb")                 # exclusive: fails if it is already there
            break
        except FileExistsError:
            continue
    if fh is None:
        raise ValueError("could not find a free name in %s" % dest)
    n = 0
    try:
        with fh:
            for chunk in chunks:
                if not chunk:
                    continue
                n += len(chunk)
                if n > limit:
                    raise TooBig("%d bytes, limit %d" % (n, limit))
                fh.write(chunk)
    except BaseException:
        # A partial file is worse than none: it looks like a valid input and is not.
        target.unlink(missing_ok=True)
        raise
    if n == 0:
        target.unlink(missing_ok=True)
        raise ValueError("the file was empty")
    resolved = target.resolve()
    if dest.resolve() not in resolved.parents:        # belt and braces over safe_name
        resolved.unlink(missing_ok=True)
        raise ValueError("refused to write outside %s" % dest)
    return {"path": str(resolved), "name": base, "bytes": n}


def listing(dest, limit=50):
    """What has been staged, newest first, so the page can offer a file picked earlier."""
    d = Path(dest)
    if not d.is_dir():
        return []
    files = [f for f in d.iterdir() if f.is_file()]
    # st_mtime_ns, not st_mtime: the float has about microsecond resolution and two files staged in
    # the same second compared equal, so "newest first" came out in whatever order the directory
    # happened to list them. The name is a tiebreak, so the order is at least stable when even the
    # nanosecond stamps match.
    files.sort(key=lambda f: (f.stat().st_mtime_ns, f.name), reverse=True)
    return [{"path": str(f.resolve()), "name": f.name, "bytes": f.stat().st_size} for f in files[:limit]]

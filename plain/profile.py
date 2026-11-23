"""Fill site_profile.json for one user and write their cluster_profile.json. Stdlib only.

The template carries the shared tool installs as absolute paths, plus `__NETID__` and `__WORKDIR__`
for the parts that differ per person. Nothing here touches the cluster.

This lives in the package rather than in each repo's `setup_profile.py` because the validation is
the interesting part and it must not drift: a netid and a workdir end up inside sbatch scripts and
inside the string ssh hands to a remote login shell, so a space or a shell metacharacter in either
is refused here, once, for every pipeline.
"""
import io
import json
import re
from pathlib import Path

# The repo that holds this package: site_profile.json sits beside it, not inside the package.
ROOT = Path(__file__).resolve().parent.parent

NETID = re.compile(r"^[a-z][a-z0-9]{1,15}$")
PATH_OK = re.compile(r"^/[A-Za-z0-9._/@+-]+$")
#: One directory name, never a path: it is appended to the workdir to form the repo's own directory
#: on the cluster.
REPO_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class ProfileError(ValueError):
    """Bad input for a profile. Callers turn this into whatever their CLI reports."""


def check(netid, workdir):
    """Validate the two per-user values, or raise ProfileError with a sentence for the user."""
    if not NETID.match(netid or ""):
        raise ProfileError("netid looks wrong: %r (expected lower-case letters and digits, "
                           "e.g. abc12)" % (netid,))
    work = (workdir or "").rstrip("/")
    if not PATH_OK.match(work):
        # Name the Windows cause: Git Bash rewrites an argument that looks like a posix path, so
        # /hpc/group/... arrives as C:/Program Files/Git/hpc/group/..., and the person did type the
        # right thing. This is the first wall a new Windows setup hits.
        hint = ""
        if ":" in (workdir or "") or "\\" in (workdir or ""):
            hint = (". If you typed an absolute cluster path in Git Bash, it rewrote it: run the "
                    "command again with MSYS_NO_PATHCONV=1, or use PowerShell")
        raise ProfileError("--workdir must be an absolute path with only letters, digits and "
                           ". _ / @ + - (got %r)%s" % (workdir, hint))
    return work


def write_profile(netid, workdir, key, out, template=None, repo=None):
    """Fill the template for one user and write it. Returns the profile dict.

    `repo` is the name of this pipeline's own directory on the cluster, and it defaults to the name
    of the directory the profile is being written into. That default is the whole point: since
    2026-11-22 each pipeline has one name in its folder, its GitHub repo and its cluster directory,
    so the right answer is already on disk. Getting it wrong is not a small mistake. Two repos that
    share a cluster directory overwrite each other's entrypoint between a push and a submit, and the
    job that runs is whichever pushed last, with no error anywhere: that happened once already,
    bd_dualgate running bd_dualrfd4's entrypoint.
    """
    work = check(netid, workdir)
    # `None` means "not given, use the folder". An empty string means someone typed `--repo-dir ""`,
    # which is a mistake and is refused below rather than quietly becoming the default.
    name = Path(out).resolve().parent.name if repo is None else repo
    if not REPO_OK.match(name or ""):
        raise ProfileError("the cluster directory name looks wrong: %r (expected one directory "
                           "name, e.g. bd_optoswitch, not a path)" % (name,))
    tpl = Path(template) if template else ROOT / "site_profile.json"
    if not tpl.is_file():
        raise ProfileError("no profile template at %s. A consumer repo gets site_profile.json from "
                           "bd_core; run sync_core.py --into <repo>." % tpl)
    text = (tpl.read_text(encoding="utf-8").replace("__NETID__", netid)
            .replace("__WORKDIR__", work).replace("__REPO__", name))
    prof = json.loads(text)
    prof.pop("_readme", None)
    prof["ssh"]["key_path"] = key
    left = re.findall(r"__[A-Z]+__", json.dumps(prof))
    if left:
        # A placeholder that survives would reach the cluster as a literal directory name, so this
        # is a hard stop rather than a warning: the template grew a field this writer does not fill.
        raise ProfileError("unfilled placeholders remain: %s" % sorted(set(left)))
    # newline="\n": write_text on Windows emits CRLF, and a profile a repo tracks would then show
    # as modified every time git touches it. Same reason the stamp is written this way.
    with io.open(str(out), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(prof, indent=2) + "\n")
    return prof

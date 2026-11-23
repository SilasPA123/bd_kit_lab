"""Fill site_profile.json for one user and write their cluster_profile.json. Stdlib only.

The template carries the shared tool installs as absolute paths, plus `__NETID__` and `__WORKDIR__`
for the parts that differ per person. Nothing here touches the cluster.

This lives in the package rather than in each repo's `setup_profile.py` because the validation is
the interesting part and it must not drift: a netid and a workdir end up inside sbatch scripts and
inside the string ssh hands to a remote login shell, so a space or a shell metacharacter in either
is refused here, once, for every pipeline.
"""
import json
import re
from pathlib import Path

# The repo that holds this package: site_profile.json sits beside it, not inside the package.
ROOT = Path(__file__).resolve().parent.parent

NETID = re.compile(r"^[a-z][a-z0-9]{1,15}$")
PATH_OK = re.compile(r"^/[A-Za-z0-9._/@+-]+$")


class ProfileError(ValueError):
    """Bad input for a profile. Callers turn this into whatever their CLI reports."""


def check(netid, workdir):
    """Validate the two per-user values, or raise ProfileError with a sentence for the user."""
    if not NETID.match(netid or ""):
        raise ProfileError("netid looks wrong: %r (expected lower-case letters and digits, "
                           "e.g. abc12)" % (netid,))
    work = (workdir or "").rstrip("/")
    if not PATH_OK.match(work):
        raise ProfileError("--workdir must be an absolute path with only letters, digits and "
                           ". _ / @ + - (got %r)" % (workdir,))
    return work


def write_profile(netid, workdir, key, out, template=None):
    """Fill the template for one user and write it. Returns the profile dict."""
    work = check(netid, workdir)
    tpl = Path(template) if template else ROOT / "site_profile.json"
    if not tpl.is_file():
        raise ProfileError("no profile template at %s. A consumer repo gets site_profile.json from "
                           "bd_core; run sync_core.py --into <repo>." % tpl)
    text = tpl.read_text(encoding="utf-8").replace("__NETID__", netid).replace("__WORKDIR__", work)
    prof = json.loads(text)
    prof.pop("_readme", None)
    prof["ssh"]["key_path"] = key
    left = re.findall(r"__[A-Z]+__", json.dumps(prof))
    if left:
        # A placeholder that survives would reach the cluster as a literal directory name, so this
        # is a hard stop rather than a warning: the template grew a field this writer does not fill.
        raise ProfileError("unfilled placeholders remain: %s" % sorted(set(left)))
    Path(out).write_text(json.dumps(prof, indent=2) + "\n", encoding="utf-8")
    return prof

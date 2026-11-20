"""Get a target structure by its accession, so a campaign can start from an id instead of a file.

Every binder run in this kit starts with a target structure, and the structure almost always starts
life as a four character code somebody read in a paper. Today that means: open a browser, find the
entry, download the file, find where the browser put it, and type that path into the form. Four
chances to end up with the wrong file, and the one that actually bites is the last one: a target
named `5djt (1).cif` in Downloads looks exactly like the right file and is a different copy.

So this fetches it here, writes it into the SAME staging directory the file picker uses, and hands
back the local path. Nothing downstream changes: `core.prepare_files` still scp's that path at
submit time, exactly as it does for a file that was picked by hand.

Two sources, each named explicitly rather than guessed from the shape of the string:

    4 characters, first one a digit     the PDB, as mmCIF          5DJT, 1TNF, 6U32
    a UniProt accession, or AF-<acc>    the AlphaFold database     P01375, AF-Q9NYL2

The AlphaFold URL is NOT built from a template here. Its model version is part of the file name
(`-model_v4.cif` today) and it has moved before, so the version is read from the database's own API
for that accession. A template would keep working until the day it silently 404s on new entries.

What comes back is the path AND the chain list, because the chain is the next thing the form needs
and picking the wrong one is the silent failure this kit keeps running into: the job starts, the
tool designs against a chain nobody meant, and sixteen hours later the result looks fine. A chain
made entirely of waters and ligands is marked as such so it is not offered as the target.

The network is reached through an injected `opener`, so the tests never do. Nothing personal is
sent: the request carries an accession, a generic client name, and nothing else.

Stdlib only.
"""
import json
import re
import urllib.error
import urllib.request

from . import structure, uploads

#: The one request header sent. Public databases ask automated clients to identify themselves; what
#: they get is the name of this kit, never a person, a machine, an address or a project.
USER_AGENT = "plain-protein-design-toolbox"

#: 64 MB, the same ceiling as a picked file. A target is a few hundred KB; a whole ribosome is tens
#: of MB and is not a binder target. Enforced while reading, so an unexpectedly huge body is never
#: held in memory in full.
LIMIT = uploads.LIMIT

#: Parsing is skipped above this, and the file is still staged. Reading 60 MB of ATOM records to
#: count chains would stall the console, and the chain list is a convenience, not the deliverable.
PARSE_LIMIT = 20 * 1024 * 1024

TIMEOUT = 30

PDB_URL = "https://files.rcsb.org/download/%s.cif"
AFDB_API = "https://alphafold.ebi.ac.uk/api/prediction/%s"

#: PDB ids are four characters and always start with a digit, which is what keeps them apart from a
#: UniProt accession without having to ask which one was meant.
_PDB = re.compile(r"^[0-9][A-Za-z0-9]{3}$")
#: UniProt's own accession pattern, from their documentation. `AF-P01375-F1` is accepted too, since
#: that is how an AlphaFold file is named and therefore what gets pasted.
_ACC = re.compile(r"^(?:AF-)?([OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})"
                  r"(?:-F[0-9]+)?$")
_TITLE = re.compile(r"^_struct\.title\s+(.+?)\s*$", re.M)


class FetchError(Exception):
    """Something the person can act on, in the same shape the rest of the API refuses with."""

    def __init__(self, code, message, hint=""):
        Exception.__init__(self, message)
        self.code, self.message, self.hint = code, message, hint

    def to_dict(self):
        return {"code": self.code, "message": self.message, "hint": self.hint}


def identify(query):
    """"5djt" -> ("pdb", "5DJT"). "af-p01375" -> ("alphafold", "P01375"). Raises otherwise.

    Deliberately strict. A near miss here would download SOMETHING, and a target that is not the
    one that was meant is worse than an error message.
    """
    q = (query or "").strip().strip(",;")
    if not q:
        raise FetchError("no_id", "type an accession first",
                         "a PDB id like 5DJT, or a UniProt accession like P01375 for AlphaFold")
    if _PDB.match(q):
        return "pdb", q.upper()
    m = _ACC.match(q.upper())
    if m:
        return "alphafold", m.group(1)
    raise FetchError("bad_id", "%r is neither a PDB id nor a UniProt accession" % q,
                     "PDB ids are four characters starting with a digit (5DJT); UniProt "
                     "accessions look like P01375 or Q9NYL2")


def _open(url, opener):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        return opener(req, timeout=TIMEOUT)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise FetchError("not_found", "nothing at %s" % url,
                             "check the accession; an AlphaFold model exists only for a UniProt "
                             "entry, and obsolete PDB entries keep their id but move")
        raise FetchError("fetch_failed", "the database answered %s" % exc.code,
                         "try again, or download it in a browser and pick the file")
    except urllib.error.URLError as exc:
        raise FetchError("offline", "could not reach %s (%s)" % (url.split("/")[2], exc.reason),
                         "this console needs the internet only for this button; everything else "
                         "works without it")


def _read(resp):
    """Read the body with the cap applied as it arrives, not after."""
    out = bytearray()
    while True:
        chunk = resp.read(262144)
        if not chunk:
            break
        out += chunk
        if len(out) > LIMIT:
            raise FetchError("too_big", "that entry is over %d MB" % (LIMIT // (1024 * 1024)),
                             "it is not a binder target; download it yourself if you really want it")
    if not out:
        raise FetchError("empty", "the database sent an empty file")
    return bytes(out)


def _alphafold_url(acc, opener):
    """Ask the database where the model is, rather than building the file name from a template."""
    with _open(AFDB_API % acc, opener) as resp:
        body = _read(resp)
    try:
        entries = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        raise FetchError("bad_answer", "the AlphaFold API did not answer with JSON")
    if not entries:
        raise FetchError("not_found", "AlphaFold has no model for %s" % acc)
    first = entries[0]
    url = first.get("cifUrl") or first.get("pdbUrl")
    if not url:
        raise FetchError("bad_answer", "the AlphaFold entry for %s carries no file URL" % acc)
    return url, first.get("uniprotDescription") or ""


def _title(text):
    """The entry's own one line title, for "is this the structure I meant". Cosmetic: never fatal."""
    m = _TITLE.search(text[:200000])
    if not m:
        return ""
    t = m.group(1).strip()
    if t in (";", "?", "."):            # a multi line title block; not worth a parser
        return ""
    return t.strip("'\"").strip()


def summarise(text, fmt="cif"):
    """Chain list for the fetched file: which chains exist, how long, and which are only solvent."""
    if len(text) > PARSE_LIMIT:
        return []
    try:
        parsed = structure.parse(text, fmt)
    except Exception:
        return []
    out = []
    for c in parsed["chains"]:
        polymer = c["n_residues"] - c["n_het"]
        out.append({"id": c["id"], "residues": c["n_residues"], "polymer": polymer,
                    "first": c["first"], "last": c["last"],
                    # Waters and ligands come through as their own chains in an mmCIF. Offering one
                    # as the target is how a run ends up designing against nothing.
                    "solvent_only": polymer == 0})
    return out


def fetch(query, dest, opener=None):
    """Download `query` into the staging directory `dest` and describe what arrived.

    Returns {"path", "name", "bytes", "source", "url", "id", "title", "chains", "suggest_chain"}.
    `path` is a local absolute path, the same kind the file picker produces, so the form field and
    everything after it work exactly as before.
    """
    opener = opener or urllib.request.urlopen
    source, ident = identify(query)
    title = ""
    if source == "pdb":
        url = PDB_URL % ident
        name = "%s.cif" % ident
    else:
        url, title = _alphafold_url(ident, opener)
        name = url.rsplit("/", 1)[-1] or ("AF-%s.cif" % ident)
    with _open(url, opener) as resp:
        body = _read(resp)
    text = body.decode("utf-8", "replace")
    if source == "pdb" and ("_atom_site." not in text and "ATOM " not in text):
        # RCSB answers 404 for an unknown id, so this is the other case: a page, a redirect, or an
        # entry with no coordinates. Staging it would put a file that is not a structure into a
        # field that is only ever read as one.
        raise FetchError("not_a_structure", "%s came back without any coordinates" % ident,
                         "check the id on rcsb.org; some entries are NMR restraints or maps only")
    saved = uploads.save([body], name, dest)
    chains = summarise(text)
    usable = [c for c in chains if not c["solvent_only"]]
    saved.update(source=source, url=url, id=ident, title=title or _title(text), chains=chains,
                 # The longest polymer chain, which is the target in almost every entry. Offered,
                 # not applied: the form shows the whole list and the person picks.
                 suggest_chain=(max(usable, key=lambda c: c["polymer"])["id"] if usable else ""))
    return saved

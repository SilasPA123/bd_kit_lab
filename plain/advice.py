"""Why a tool is unusable, and what to do about it. Pure: no cluster call, no transport. Stdlib only.

`api.health` reports a tool as `blocked`, `missing`, `no_profile` or `unwired`, with the paths that
failed. That is a diagnosis, not an instruction. For the person who built the toolbox,
"bindcraft2: blocked, NOACCESS /hpc/home/xyz12/.local/share/venv/bin/python" is enough. For a lab
member it is a dead end: they cannot tell whether the tool is broken, not installed, or simply
somebody else's, and nothing on the screen says whom to ask.

Three sources, kept apart on purpose:

    the failure statuses                       -> the cause      (from the cluster)
    the owner of the deepest visible directory -> whom to ask    (from the cluster)
    registry.ACCESS                            -> install job, self-fix, whose it is

and one that is neither: the alternatives, which are the tools in the same category that came back
`ok` IN THIS health run, so the suggestion cannot go stale.

The rule everything here follows: never invent an action. A tool with no ACCESS entry and no
discoverable owner gets the generic action for its status, which is still true and still useful. A
made-up install command would send someone to run a job that does not exist.
"""
from .registry import ACCESS, REGISTRY

#: Owners nobody in the lab can negotiate with: /opt/apps and the OIT module tree live here.
_SYSTEM = ("root", "bin", "daemon")

#: Worst first. The problem that decides the cause sentence. UNSET outranks MISSING because it has a
#: different answer: nothing is broken, the kit simply never carried that path.
_ORDER = ("NOACCESS", "NOEXEC", "NOREAD", "NOWRITE", "UNSET", "MISSING", "UNCHECKED")

#: What a profile key is, in words. The key is matched as a substring, so the order matters:
#: `install_path` must not be read as a plain "path", and `source_bin` is a binary, not a directory.
_ROLES = (
    (("venv", "conda", "env_path"), "its virtual environment"),
    (("weight", "param", "ckpt", "checkpoint"), "its weights directory"),   # every role is a SINGULAR noun: the cause sentences conjugate for one
    (("container", "image", "sif"), "its container image"),
    # "hbplus" is in the list because a program name carries no generic word: hbplus_path is an
    # executable, and without it the fallback below would call it an install directory.
    (("bin", "exe", "binary", "script", "hbplus"), "its executable"),
    (("cache", "hf_home", "msa"), "its model cache"),
    (("install", "repo", "src", "dir", "path", "home"), "its install directory"),
)


def _role(key):
    k = (key or "").lower()
    for needles, text in _ROLES:
        if any(n in k for n in needles):
            return text
    return "a path it needs"


def _worst(problems):
    def rank(p):
        st = p.get("status", "UNCHECKED")
        return _ORDER.index(st) if st in _ORDER else len(_ORDER)
    return sorted(problems, key=rank)[0] if problems else None


def alternatives(name, ok_tools, limit=3):
    """Tools that came back `ok` and do a comparable job: same category, or an overlapping `best_for`.

    Registry facts, not a claim that they are equivalent. af3 and esmfold2 both predict structures and
    are not interchangeable, which is why the page offers these as "usable instead", never as "the
    same thing".
    """
    me = REGISTRY.get(name) or {}
    tags, cat = set(me.get("best_for") or []), me.get("category")
    scored = []
    for other in sorted(ok_tools):
        if other == name:
            continue
        o = REGISTRY.get(other) or {}
        shared = tags & set(o.get("best_for") or [])
        if shared or (cat and o.get("category") == cat):
            scored.append((-len(shared), other))
    scored.sort()
    return [n for _s, n in scored[:limit]]


def _driver_advice(name, problems, ok_tools):
    """A driver has no paths of its own: it is unusable because something it launches is."""
    need = [p["path"] for p in problems if p.get("key") == "needs"]
    anyof = [p["path"] for p in problems if p.get("key") == "needs_any"]
    if need:
        cause = "it drives other tools, and %s %s not usable by you" % (
            ", ".join(need), "is" if len(need) == 1 else "are")
        action = "fix %s first, then this one needs no setup of its own" % need[0]
    else:
        cause = "it needs one of %s, and none of them is usable by you" % ", ".join(anyof)
        action = "get any one of them working, then this one follows"
    return {"cause": cause, "action": action, "path": None, "ask": None, "install": None,
            "self_fix": None, "owner_kind": None, "instead": alternatives(name, ok_tools)}


def for_tool(name, status, problems, owners=None, me=None, ok_tools=()):
    """One cause, one action, and what is usable instead. `None` for a tool that is fine.

    `owners` maps a profile path to {"dir", "user"}: the deepest directory on the way to it that this
    account could still see, and who owns that directory. That is the honest answer to "whom do I
    ask", because the first directory you cannot enter is exactly where the permission stops.
    """
    if status == "ok":
        return None
    problems = problems or []
    if (REGISTRY.get(name) or {}).get("driver"):
        return _driver_advice(name, problems, ok_tools)

    acc = ACCESS.get(name) or {}
    bad = _worst(problems)
    path = (bad or {}).get("path")
    own = (owners or {}).get(path) or {}
    owner, owner_dir = own.get("user") or None, own.get("dir") or None
    mine = bool(owner and me and owner == me)

    out = {"cause": _cause(status, bad),
           "action": _action(name, status, acc, owner, owner_dir, mine, bad),
           "path": path or None,
           "ask": ({"user": owner, "dir": owner_dir} if owner and not mine and status == "blocked" else None),
           "install": acc.get("install"), "self_fix": acc.get("self_fix"),
           "owner_kind": acc.get("owner_kind"), "instead": alternatives(name, ok_tools)}
    note = acc.get("note")
    if status == "unwired":
        note = (REGISTRY.get(name) or {}).get("blocked") or note
    if note:
        out["note"] = note
    return out


def _cause(status, bad):
    if status == "no_profile":
        return "your cluster_profile.json has no block for this tool, so nothing about it was checked"
    if status == "unwired":
        return "this kit has no adapter for it, so it cannot be run from here at all"
    if not bad:
        return "the health check found no usable path for it"
    st, role = bad.get("status"), _role(bad.get("key"))
    if st == "NOACCESS":
        return "%s exists, but a directory on the way to it is closed to your account" % role
    if st == "NOEXEC":
        if role == "its virtual environment":
            return "the Python inside %s is not executable by you" % role
        if role == "its executable":
            return "it is there, but it has no execute bit for your account"
        return "%s is not executable by you" % role
    if st == "NOREAD":
        return "%s is not readable by you" % role
    if st == "NOWRITE":
        return "%s is not writable by you" % role
    if st == "UNSET":
        return ("%s is not in your profile: it sits under another person's directory, so the kit does "
                "not ship the path" % role)
    if st == "MISSING":
        return "%s is not where your profile says it is" % role
    return "the health check returned no verdict for %s" % role


def _action(name, status, acc, owner, owner_dir, mine, bad=None):
    kind = acc.get("owner_kind")
    if (bad or {}).get("status") == "UNSET":
        # Nothing is broken and nobody has to change a permission: the path was never shipped. The
        # only move is to ask for it, so the sentence says exactly where to put the answer.
        return ("ask the lab for %s and put it in `cluster_profile.json` under `tools.%s.%s`: it is "
                "another group's install, so the kit does not carry its path."
                % (acc.get("ask_lab") or "that path", name, bad.get("key")))
    if status == "blocked":
        if acc.get("self_fix"):
            return ("run `%s`: it copies what you need into your own space instead of changing anyone "
                    "else's files" % acc["self_fix"])
        if owner in _SYSTEM:
            # /opt/apps and the OIT module tree are owned by root. "ask root for chmod 711" is advice
            # nobody can act on, and it would send a lab member to argue with a system directory.
            return ("that is a system directory (owned by %s), not the lab's, so nobody here can open it. "
                    "Tell the lab, who can ask Duke OIT." % owner)
        if mine:
            return "that directory is yours: `chmod 711 %s` opens it without making it world readable" % owner_dir
        if owner:
            who = "%s, who owns %s," % (owner, owner_dir)
        elif kind == "foreign":
            who = "the group that owns the install"
        else:
            who = "the lab"
        tail = ("an install under a private home needs it on the home and on ~/.local too"
                if owner_dir and "/home/" in owner_dir
                else "read and execute is enough, nothing has to be writable")
        return "ask %s to let your account in (`chmod 711`): %s. Do not change it yourself." % (who, tail)
    if status == "missing":
        if acc.get("self_fix"):
            return "run `%s` to put your own copy in place" % acc["self_fix"]
        if kind == "module":
            return "nothing of ours is missing: check the module is still on the cluster, then tell the lab"
        if acc.get("install"):
            return ("it is not installed where your profile points. In the lab's toolbox copy, `%s` builds "
                    "it as a compute-node job, run by whoever owns the install directory." % acc["install"])
        return "check that path in cluster_profile.json; if the install moved, ask the lab for the new one"
    if status == "no_profile":
        return "re-run `python setup_profile.py --netid <you> --workdir <your cluster dir>` to rebuild it"
    if status == "unwired":
        # The registry's `blocked` text is the REASON there is no adapter, not an instruction: it is
        # carried as a note, so that "action" never tells someone to go and do a paragraph of prose.
        return "nothing on the cluster is broken: ask for an adapter if you need this tool"
    return "open the Tools screen and refresh the health check, then read the reason there"

"""The console's routes that need no cluster, as one pure function.

WHY THIS EXISTS. `ui/server.py`'s 50 handlers live inside `create_app`, as closures over `prof`,
`transport` and `writer`, so nothing outside that process can call them. Measured, not assumed:
all 50, none at module level. That was fine while the only front end was the server itself. It
stops being fine the moment a SECOND front end has to answer the same routes, which is a static
page running this payload in Pyodide, with no server and no cluster behind it.

Two front ends answering one route from two bodies of code is exactly the divergence this repo
spends its tests preventing. `configs.py` absorbed `brief.py`'s file builders for that reason, and
a test pins that both emit the same bytes. So the routes that need no cluster live here, once, and
both front ends call this.

THE LINE IS THE ONE THE THREE SEAMS ALREADY DRAW. A route belongs here if it never reaches
`core.ssh` or `core.scp_*`, which means it never needs a transport, a writer or a fetcher. 23 of
the console's 40 routes are on this side, and the generation and tool-wiring routes are all of
them. The other 17 submit, list, tail, cancel or fetch, and they stay in `ui/server.py` because a
cluster is what makes them mean anything.

WHAT THIS DELIBERATELY DOES NOT DO. No FastAPI, no Request, no async, no `await`: Pyodide cannot
have FastAPI (it needs pydantic, which is compiled), so a route that mentions it is a route the
static page cannot answer. It takes plain values and returns plain values, which is also why it is
testable without starting a server.

Two things come from the caller rather than from here, because they are not this module's to know:

  `prof`     the cluster profile. The server reads it from `cluster_profile.json`; the static page
             is given it by the person, since it holds their NetID and their run directory and has
             no business in a public repo.
  `staging`  where a built or picked file is written, or None for a console with no staging dir.
             On the server that is `uploads/`; in the browser it is Pyodide's in-memory filesystem,
             which is a real filesystem as far as `configs.write` is concerned. That it works for
             both is the reason `configs.write` was written against a path instead of a request.
"""

import io
import os

from plain import (api, brief as brief_mod, chain as chain_mod, configs as configs_mod,
                   core, package as package_mod, pipeline as pipeline_mod,
                   presets as presets_mod, schema, uploads as uploads_mod, validate)


#: Every route this module answers, as (method, path). Exported so a test can hold the console's
#: own route table against it and name what is not covered, instead of the two drifting quietly.
ROUTES = (
    ("GET", "/api/tools"),
    ("GET", "/api/schema"),
    ("GET", "/api/brief"),
    ("GET", "/api/chain/links"),
    ("GET", "/api/presets"),
    ("GET", "/api/config/catalogue"),
    ("GET", "/api/config/saved"),
    ("POST", "/api/preview"),
    ("POST", "/api/brief/apply"),
    ("POST", "/api/config/form"),
    ("POST", "/api/config/build"),
    ("POST", "/api/presets/expand"),
    ("POST", "/api/pipeline/flow"),
    ("POST", "/api/pipeline/build"),
    ("POST", "/api/package/build"),
)


# --------------------------------------------------------------------------- shared problem shapes

def refusal(exc, tool):
    """An adapter refusal or an incomplete profile, as a problem the page can show.

    `SystemExit` is a BaseException: unguarded it escapes every exception handler a web framework
    installs, so an adapter that refuses a combination would kill the request instead of answering
    it. A `KeyError` means the profile has no block for something an adapter subscripts
    (`prof["runtime"][...]`), which is what a hand-edited or half-written profile looks like from
    in here.
    """
    if isinstance(exc, KeyError):
        return {"param": None, "code": "profile_incomplete", "severity": "error",
                "message": "your profile has no %s entry, which %s needs. Re-create it with "
                           "setup_profile.py, or check that key in cluster_profile.json"
                           % (exc, tool)}
    return {"param": None, "code": "refused", "severity": "error", "message": str(exc)}


def no_staging(exc):
    return {"param": "target", "code": "no_staging", "severity": "error",
            "message": "%s This console was started without a staging directory, so the file this "
                       "tool is driven by cannot be written." % exc}


def job_request(body):
    """The common shape of a job request: (tool, params, slurm overrides, label)."""
    tool = str(body.get("tool") or "")
    params = {k: str(v) for k, v in (body.get("params") or {}).items() if str(v) != ""}
    overrides = {k: str(v) for k, v in (body.get("slurm") or {}).items() if str(v) != ""}
    if str(body.get("cpu", "")).lower() == "true":
        overrides["_force_cpu"] = True
    return tool, params, overrides, str(body.get("label") or "") or None


def after_of(st):
    """A step's parents, as the page sends them: nothing, one index, or several.

    Several is not a curiosity, it is the AND-gate: one predictor stage per target, compared by the
    design they share. Coercing this to a single int is how a dual-target pipeline would quietly
    become a linear one that answered the first question twice.
    """
    a = st.get("after")
    if a in (None, ""):
        return None
    if isinstance(a, (list, tuple)):
        return [int(x) for x in a if str(x) != ""]
    return int(a)


def stage_request(body):
    """The stages of a chain, as the page sends them. Every value becomes a string, as always.

    This lives here rather than in the console even though `/api/chain/plan` is a CLUSTER route and
    is staying there. The shape a page sends is not the cluster's business: it is the same JSON
    whether the thing that answers it has a transport or not, and the one piece of real judgement in
    it is `after_of`, whose own docstring says what a second copy would cost.
    """
    out = []
    for st in (body.get("stages") or []):
        st = st or {}
        out.append({
            "tool": str(st.get("tool") or ""),
            "params": {k: str(v) for k, v in (st.get("params") or {}).items() if str(v) != ""},
            "overrides": {k: str(v) for k, v in (st.get("slurm") or {}).items() if str(v) != ""},
            "after": after_of(st),
            "root": bool(st.get("root")),
            "label": str(st.get("label") or ""),
        })
    return out


def step_request(body):
    """A pipeline as the page sends it: a brief, plus steps in the same shape as a chain's."""
    return {"brief": body.get("brief") or {},
            "steps": stage_request({"stages": body.get("steps") or body.get("stages") or []})}


def _need_staging(staging, what):
    if staging is None:
        raise api.ApiError("no_staging", "this console was started without a staging directory",
                           "restart it without --read-only to %s" % what)


# --------------------------------------------------------------------------- the routes

def _tools(_q, _b, _prof, _staging):
    return api.tool_catalog()


def _schema(_q, _b, prof, _staging):
    """Typed parameters for every tool. Static data: no cluster call, so no cache either.

    `slurm_defaults` carries what THIS profile would actually give the job, so the Slurm fold shows
    the real values as placeholders. A hardcoded example there is read as the value in force, and
    the schema's `time` example (04:00:00) is not the frozen profile's 12:00:00.
    """
    return {"tools": schema.catalogue(), "run_fields": schema.RUN_FIELDS,
            "drivers": list(schema.DRIVERS),
            "slurm_defaults": {"gpu": prof.get("slurm", {}),
                               "cpu": prof.get("cpu_slurm", prof.get("slurm", {}))}}


def _brief(_q, _b, _prof, staging):
    """The brief's fields, the generators it can drive, and why the others it cannot."""
    return {"fields": brief_mod.FIELDS, "tools": list(brief_mod.TOOLS),
            "unsupported": brief_mod.UNSUPPORTED, "staging": staging is not None}


def _chain_links(_q, _b, _prof, _staging):
    """Which tool can follow which, with the conversion each link performs, and the refusals.

    `why_not` matters more than `followers`: a pair that is not offered and a pair that is offered
    and quietly does nothing look identical from the form, and only one of them is safe.
    """
    return {"followers": {t: chain_mod.followers(t) for t in schema.catalogue()
                          if chain_mod.followers(t)},
            "links": [{"from": a, "to": b, "param": l.param, "note": l.note}
                      for (a, b), l in sorted(chain_mod.LINKS.items())],
            "why_not": [{"from": a, "to": b, "message": m}
                        for (a, b), m in sorted(chain_mod.WHY_NOT.items())]}


def _presets(_q, _b, _prof, _staging):
    """Named starting points, each carrying what the pipeline it is named after does and this kit
    does not. An unavailable preset is still listed, with its reason."""
    return {"presets": presets_mod.catalogue()}


def _config_catalogue(query, _b, _prof, staging):
    """Every config file, with the form it has or the reason it has none, plus the shared settings.
    `tools` narrows it to the tools in play, comma separated."""
    tools = str((query or {}).get("tools") or "")
    picked = tuple(t for t in tools.split(",") if t.strip()) or None
    return dict(configs_mod.catalogue(picked), staging=staging is not None,
                saved=configs_mod.saved_list(staging) if staging else [])


def _config_saved(query, _b, _prof, staging):
    """The configs kept by name, or one of them back as a form.

    Called saved CONFIGS and not presets on purpose: `plain/presets.py` already exists here and
    means a whole pipeline. These are one file, built once and reused, which is how an arm starts
    from the last one and changes two numbers.
    """
    _need_staging(staging, "save a config here")
    name = str((query or {}).get("name") or "")
    if not name:
        return {"saved": configs_mod.saved_list(staging)}
    try:
        return configs_mod.saved_read(staging, name)
    except ValueError as exc:
        raise api.ApiError("not_found", str(exc))


def _preview(_q, body, prof, _staging):
    """Validate a parameter set and render the script it would produce. Creates nothing.

    No directory, no upload, no sbatch: `core.prepare_files(..., upload=False)` only rewrites the
    local paths to the remote ones they would be given, and `render_sbatch` is a pure function. The
    run id is provisional, because it carries the current time and the real one is taken when the
    run is actually sent.
    """
    tool, params, overrides, label = job_request(body)
    problems = validate.validate(tool, params)
    if validate.errors(problems):
        return {"ok": False, "problems": problems}
    try:
        run_id = core.new_run_id(tool, label)
        run_dir = "%s/%s" % (prof["runs"]["base_dir"], run_id)
        # An adapter may refuse a combination the schema alone cannot express (rfd4's mode,
        # rfaa's either/or, raygun's template length).
        remote = core.prepare_files(tool, params, prof, run_dir, upload=False)
        script = core.render_sbatch(tool, remote, prof, run_dir, overrides)
    except (SystemExit, KeyError) as exc:
        return {"ok": False, "problems": problems + [refusal(exc, tool)]}
    uploads = [{"param": k, "local": params[k], "remote": remote[k]}
               for k in sorted(params) if remote.get(k) != params.get(k)]
    return {"ok": True, "problems": problems, "run_id": run_id, "run_dir": run_dir,
            "uploads": uploads, "script": script, "submitted": False}


def _brief_apply(_q, body, prof, staging):
    """One brief, one tool, that tool's own spelling of it. Writes only into the staging dir.

    The notes are the point of this route as much as the parameters: the same four facts are
    spelled four different ways by four generators, and a wrong spelling does not fail, it runs and
    ignores the field.
    """
    try:
        params, notes, problems = brief_mod.apply(body.get("brief") or {},
                                                  str(body.get("tool") or ""), staging=staging)
    except ValueError as exc:
        return {"ok": False, "params": {}, "notes": [], "problems": [no_staging(exc)]}
    return {"ok": not problems, "params": brief_mod.fill_profile_paths(params, prof),
            "notes": notes, "problems": problems}


def _config_form(_q, body, _prof, _staging):
    """The form for one config file, filled in: defaults, then the shared settings, then the
    brief's facts, then anything already typed on the file itself.

    `brief_filled` names the fields the brief answered, so the page can show them as ANSWERED
    instead of asking the same question in a second spelling. It is read off the brief at the time
    and never off the declaration, because whether a field is answered can depend on WHICH one it
    is: a brief describes one target, so it fills row 0 of a multi-target campaign and says nothing
    about a second row you add by hand.
    """
    tool, param = str(body.get("tool") or ""), str(body.get("param") or "")
    if not configs_mod.builds(tool, param):
        why = configs_mod.UNSUPPORTED.get((tool, param))
        raise api.ApiError("no_form", why or "%s's %s has no form in this kit" % (tool, param),
                           "give the file's path in the field instead")
    values = configs_mod.values_for(tool, param, body.get("brief") or None,
                                    body.get("settings") or {}, body.get("values") or {})
    fields = configs_mod.fields(tool, param, values)
    spec = configs_mod.spec(tool, param)
    return {"tool": tool, "param": param, "mode": "declared" if spec else "derived",
            "fields": fields or {}, "values": values,
            "title": spec.title if spec else "%s %s" % (tool, param),
            "note": spec.note if spec else "",
            "fmt": configs_mod.fmt_of(tool, param),
            "repeats": sorted(spec.repeats) if spec else [],
            "brief_filled": sorted(configs_mod.from_brief(tool, param, body.get("brief") or {}))}


def _config_build(_q, body, prof, staging):
    """Write the file and answer with its path and its text.

    The text comes back whether or not the file was written, because the rule in this kit is that
    nothing is used before it has been shown. Nothing here reaches the cluster: the built file is
    staged exactly like a picked one, and `core.prepare_files` scp's it at submit time from that
    path, so the submit path is unchanged.
    """
    _need_staging(staging, "build a config here")
    tool, param = str(body.get("tool") or ""), str(body.get("param") or "")
    if not configs_mod.builds(tool, param):
        raise api.ApiError("no_form", "%s's %s has no form in this kit" % (tool, param))
    fields = body.get("fields") or None
    text, problems = configs_mod.build(tool, param, body.get("values") or {}, fields)
    out = {"ok": not problems, "text": text, "problems": problems, "path": None}
    if problems:
        return out
    name = str(body.get("name") or "").strip() or "%s_%s" % (tool, param)
    staged = configs_mod.write(text, name, staging, configs_mod.fmt_of(tool, param))
    out["path"] = brief_mod.fill_profile_paths({param: staged["path"]}, prof)[param]
    out["name"] = staged["name"]
    # Read back rather than report what was built: `fill_profile_paths` resolves `{runs_base}`
    # INSIDE the written file, so the text built a moment ago is not the text the job will get.
    # Showing the earlier one would break the kit's own rule that nothing is used before it has
    # been shown, in the quietest way possible: by one substitution.
    out["text"] = _read_text(out["path"])
    if str(body.get("save", "")).lower() == "true":
        out["saved"] = configs_mod.saved_save(staging, name, tool, param,
                                              body.get("values") or {}, fields)
        out["saved_list"] = configs_mod.saved_list(staging)
    return out


def _presets_expand(_q, body, prof, staging):
    """A preset plus a brief, as stages ready to be planned. Nothing is planned here."""
    try:
        r = presets_mod.expand(str(body.get("preset") or ""), body.get("brief") or {},
                               staging=staging)
    except ValueError as exc:
        return {"ok": False, "stages": [], "notes": [], "problems": [no_staging(exc)]}
    for st in r["stages"]:
        st["params"] = brief_mod.fill_profile_paths(st["params"], prof)
    return r


def _pipeline_flow(_q, body, _prof, staging):
    """The pipeline as a graph, with the choices available at every node and gap.

    Everything the editor needs for one redraw, in one call: the nodes and edges, the problems, the
    notes saying what was filled in from the brief and why, what else could do each step's job, and
    what could be inserted in each gap. It reaches nothing and writes nothing, so the page may call
    it on every keystroke, which is also the reason it belongs on this side of the line: a route
    called per keystroke that needed a cluster would be a cluster call per keystroke.
    """
    req = step_request(body)
    try:
        f = pipeline_mod.flow(req, staging=staging)
    except ValueError as exc:
        return {"nodes": [], "edges": [], "notes": [], "ok": False, "problems": [no_staging(exc)]}
    steps = req["steps"]
    f["alternatives"] = [pipeline_mod.alternatives(steps, i) for i in range(len(steps))]
    f["inserts"] = [pipeline_mod.insertable(steps, i) for i in range(len(steps) + 1)]
    return f


def _pipeline_build(_q, body, prof, staging):
    """A pipeline, as stages ready for `/api/chain/plan`. Nothing is planned or submitted here.

    It is the same object `/api/presets/expand` returns, because a preset IS a pipeline: what the
    person edits afterwards goes down this path instead, and the two cannot drift. They now also
    resolve `{runs_base}` through the same call, which they did not when one of them lived in the
    console and the other here.
    """
    try:
        b = pipeline_mod.build(step_request(body), staging=staging)
    except ValueError as exc:
        return {"ok": False, "stages": [], "notes": [], "problems": [no_staging(exc)]}
    for st in b["stages"]:
        st["params"] = brief_mod.fill_profile_paths(st["params"], prof)
    return b


def _package_build(_q, body, _prof, staging):
    """Write a run package: the stages, plus every file they name, as one zip in staging.

    This is the handover to a machine that has the ssh key. The package is a REQUEST and not an
    authorization: there is no plan in it, because a `plan_token` is the sha256 of the rendered
    script and a plan needs an ssh round trip, so whoever receives it plans, shows, asks and sends.

    **It must not resolve `{runs_base}`, and that is the one way this differs from
    `/api/pipeline/build`.** That route fills the profile's run directory into a generated config,
    because the console is about to submit with that profile. A package is handed to somebody else,
    whose run directory is the one that counts, so the token survives into the archive and the
    receiving end resolves it. A package carrying one machine's run directory is a package that is
    wrong on every other machine.

    The bytes go to a file rather than into this answer: a package carries its inputs, so it can be
    hundreds of megabytes, and base64 inside a JSON body would be a third of that again held in
    memory twice.
    """
    _need_staging(staging, "write a package here")
    req = step_request(body)
    try:
        b = pipeline_mod.build(req, staging=staging)
    except ValueError as exc:
        return {"ok": False, "path": None, "problems": [no_staging(exc)]}
    if not b.get("ok"):
        return {"ok": False, "path": None, "problems": b.get("problems") or [],
                "notes": b.get("notes") or []}
    # Provenance for whoever reads the plan: a file whose path the REQUEST supplied was picked or
    # fetched, and one whose path only exists because the build invented it was built here.
    #
    # Two wrong versions preceded this, and both are worth leaving as a warning. "Is it inside the
    # staging directory" fails because in the console `uploads/` IS the staging directory, so a
    # picked file and a generated one sit side by side. "Did the request name the parameter" fails
    # because a brief names no parameters at all: measured, a one-step rfd3 request names NOTHING
    # and the build produces `pdb`, `spec` and `n_batches`. The `pdb` came from the brief's target,
    # which is a file somebody chose, and the `spec` did not exist until this call.
    supplied = {str(v) for st in req["steps"] for v in (st.get("params") or {}).values()}
    supplied |= {str(v) for v in (body.get("brief") or {}).values()}
    origins = {}
    for i, st in enumerate(b["stages"]):
        for param in package_mod.file_params(str(st.get("tool") or "")):
            v = str((st.get("params") or {}).get(param) or "")
            if v and v not in supplied:
                origins[(i, param)] = "built"
    label = str(body.get("label") or "").strip() or None
    try:
        raw = package_mod.write(b["stages"], brief=body.get("brief") or None, label=label,
                                origins=origins)
    except api.ApiError:
        raise
    name = "%s.plainpkg.zip" % (uploads_mod.safe_name(label, fallback="run") if label else "run")
    out = os.path.join(str(staging), name)
    with io.open(out, "wb") as fh:
        fh.write(raw)
    return {"ok": True, "path": out, "name": name, "bytes": len(raw),
            "sha256": package_mod._sha(raw), "problems": [], "notes": b.get("notes") or [],
            "stages": [st["tool"] for st in b["stages"]]}


def _read_text(path):
    """Read a file this module just wrote. A function so Pyodide's filesystem and the real one are
    reached the same way, and so a test can see that the read-back happens at all."""
    import io
    return io.open(str(path), encoding="utf-8").read()


_TABLE = {
    ("GET", "/api/tools"): _tools,
    ("GET", "/api/schema"): _schema,
    ("GET", "/api/brief"): _brief,
    ("GET", "/api/chain/links"): _chain_links,
    ("GET", "/api/presets"): _presets,
    ("GET", "/api/config/catalogue"): _config_catalogue,
    ("GET", "/api/config/saved"): _config_saved,
    ("POST", "/api/preview"): _preview,
    ("POST", "/api/brief/apply"): _brief_apply,
    ("POST", "/api/config/form"): _config_form,
    ("POST", "/api/config/build"): _config_build,
    ("POST", "/api/presets/expand"): _presets_expand,
    ("POST", "/api/pipeline/flow"): _pipeline_flow,
    ("POST", "/api/pipeline/build"): _pipeline_build,
    ("POST", "/api/package/build"): _package_build,
}


def handles(method, path):
    """Is this route answered here? Asked by the server, so a route this module has not taken over
    yet keeps its own handler instead of 404ing."""
    return (str(method).upper(), str(path)) in _TABLE


def handle(method, path, query=None, body=None, prof=None, staging=None):
    """Answer one route. Returns the payload; raises `api.ApiError` the way the handlers did.

    `query` and `body` are plain dicts, so the caller does the unwrapping its own framework needs
    and this stays the same function for a server, a browser and a test.
    """
    key = (str(method).upper(), str(path))
    fn = _TABLE.get(key)
    if fn is None:
        raise api.ApiError("no_route", "%s %s is not a cluster-free route" % key,
                           "it needs a transport, so it lives in the console's own server")
    return fn(query or {}, body or {}, prof if prof is not None else {}, staging)

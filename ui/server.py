"""Local web server for the plain toolbox.

Steps 1 to 4 of docs/GUI_SPEC.md: the run list, the per-user tool access, the typed parameter schema,
`/api/preview` (renders the exact sbatch without creating, uploading or submitting anything),
`/api/structure`, `/api/runs/plan` (that plus the preconditions that need the cluster), and
`POST /api/runs`, which sends a plan that was already shown and is the ONLY route that writes.

Reading and writing use different objects. Everything the page reads goes through a
`ReadOnlyTransport`, which refuses every write verb; submitting goes through a separate `Writer`, and
`--read-only` simply does not create one, so that server cannot submit at all.

    ui/.venv/Scripts/python ui/server.py            # Windows;  ui/.venv/bin/python on Linux or macOS
    python ui/server.py --port 8765 --no-browser

Binds to 127.0.0.1 only. Every /api call needs the per-session token that this server embeds in the page it
serves, and the Host and Origin headers must be loopback, so another web page open in the same browser
can neither read the token nor trigger a call. The transport is ReadOnlyTransport: this process cannot
submit, cancel or write on the cluster even if a route asked it to.
"""
import argparse
import os
import re
import secrets
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, Request                                    # noqa: E402
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse  # noqa: E402

from plain import (api, brief as brief_mod, chain as chain_mod, configs as configs_mod,  # noqa: E402
                   core, pipeline as pipeline_mod,
                   demo as demo_mod, metrics, outputs as out_mod, pdbfetch, plan as planning,
                   presets as presets_mod, schema, structure, submit as submitting,
                   uploads as up_mod, validate)
from plain.transport import ReadOnlyTransport, SshTransport                  # noqa: E402
from plain import onsite                                                     # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
LOOPBACK = ("127.0.0.1", "localhost", "[::1]", "::1")
_STATUS = {"bad_run_id": 400, "cluster_unreachable": 502, "sacct_failed": 502, "squeue_failed": 502,
           "no_such_plan": 409, "plan_changed": 409, "plan_failed_checks": 409,
           "confirmation_required": 428, "read_only": 403, "demo_mode": 403,
           "mkdir_failed": 502, "upload_failed": 502, "sbatch_failed": 502, "write_failed": 502,
           "unknown_path": 400, "nothing_chosen": 400, "too_big": 413, "fetch_failed": 502,
           "empty_file": 400, "no_staging": 403,
           # plain/pdbfetch.py. "not_found" is 404 and not 502 on purpose: a typed accession that
           # does not exist is the person's to fix, and an error page that blames the network sends
           # them to check their wifi instead of their id.
           "no_id": 400, "bad_id": 400, "not_found": 404, "not_a_structure": 400,
           "offline": 502, "bad_answer": 502, "empty": 502,
           "bad_job_id": 400, "not_cancellable": 409, "cancel_failed": 502, "no_outputs": 404,
           "chain_broken": 409, "unknown_preset": 404,
           # plain/configs.py. All three are the person's to fix, not the server's or the cluster's:
           # a file this kit has no form for, a path that is not a config, a file that is not JSON.
           "no_form": 400, "bad_suffix": 400, "not_a_config": 400}


def _refusal(exc, tool):
    """An adapter refusal or an incomplete profile as a problem the page can show.

    SystemExit is a BaseException: unguarded it escapes every exception handler FastAPI installs, so
    an adapter that refuses a combination would kill the request instead of answering it. A KeyError
    means the profile has no block for something an adapter subscripts (`prof["runtime"][...]`), which
    is what a hand-edited or half-written cluster_profile.json looks like from in here.
    """
    if isinstance(exc, KeyError):
        return {"param": None, "code": "profile_incomplete", "severity": "error",
                "message": "your profile has no %s entry, which %s needs. Re-create it with "
                           "setup_profile.py, or check that key in cluster_profile.json" % (exc, tool)}
    return {"param": None, "code": "refused", "severity": "error", "message": str(exc)}


def _job_request(body):
    """The common shape of a job request: (tool, params, slurm overrides, label)."""
    tool = str(body.get("tool") or "")
    params = {k: str(v) for k, v in (body.get("params") or {}).items() if str(v) != ""}
    overrides = {k: str(v) for k, v in (body.get("slurm") or {}).items() if str(v) != ""}
    if str(body.get("cpu", "")).lower() == "true":
        overrides["_force_cpu"] = True
    return tool, params, overrides, str(body.get("label") or "") or None


class TtlCache(object):
    """Tiny per-key TTL cache so a page refresh never turns into one ssh call per widget."""

    def __init__(self, ttl):
        self.ttl, self._data, self._locks, self._guard = ttl, {}, {}, threading.Lock()

    def get(self, key, fn, ttl=None):
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:                                   # one ssh at a time per key
            hit = self._data.get(key)
            if hit and time.time() - hit[0] < (self.ttl if ttl is None else ttl):
                return hit[1], hit[0]
            val = fn()
            self._data[key] = (time.time(), val)
            return val, self._data[key][0]

    def clear(self):
        with self._guard:
            self._data.clear()


#: The session cookie's base name. The real name carries the PORT, because cookies are scoped by
#: host and NOT by port: two consoles on one machine would otherwise overwrite each other's session.
#: That is also why the cookie must never hold the API token; see `index`.
COOKIE = "plain_session"


def cookie_name(port=None):
    return COOKIE if not port else "%s_%d" % (COOKIE, int(port))


def create_app(prof, transport, token, ttl=30, writer=None, audit_log=None, fetcher=None,
               outputs_dir=None, uploads_dir=None, demo=False, onsite_mode=False,
               session_id=None, cookie=None):
    """`transport` is read-only and serves everything. `writer` is the ONLY way anything is written,
    and without one this server has no way to submit: the route is still there, and it refuses.

    `audit_log` is a path, and tests must pass one of their own: the default is the kit's `audit.log`,
    which is a record of real submissions, and a test run writing into it would put entries there that
    never happened. That is exactly what the first version of this did.

    `demo` does not change a single route. It says that the answers this app serves are fixtures
    (see `plain/demo.py`), so `/api/me` can report it and the page can say so permanently. It is a
    flag and not a guess from the transport's type on purpose: a server that serves fixtures without
    saying so is the one way this feature could mislead somebody.

    `onsite_mode` is the same kind of flag for the opposite situation, and it is reported for the
    same reason. In onsite mode the commands run on THIS machine because this machine is the
    cluster, so there is no ssh and nothing to fail to connect: a console started that way by
    mistake somewhere else would answer every read about the wrong computer and label it the
    cluster. `plain/onsite.py` refuses to build without Slurm for that reason, and this flag is so
    the page can say which mode it is in rather than leaving it to be inferred.
    """
    app = FastAPI(title="plain", docs_url=None, redoc_url=None, openapi_url=None)
    # Two DIFFERENT secrets, and keeping them different is the whole point. `token` authorises the
    # API and lives only in the page's own markup. `session_id` is what says "you were given the
    # link", and it is the only one that ever travels in a URL or a cookie. The first version used
    # one value for both, so a cookie that reached another loopback port WAS API access.
    session_id = session_id or secrets.token_urlsafe(24)
    cookie = cookie or COOKIE
    app.state.session_id = session_id      # how a test gets it without the server printing it
    app.state.cookie = cookie
    cache = TtlCache(ttl)
    plans = submitting.PlanStore()
    log_path = audit_log or submitting.audit_path(prof)
    # Both default to writing inside the kit, so tests must be given their own.
    out_base = outputs_dir
    # No default at all: with no staging directory the file picker refuses, the same way the
    # download refuses without a fetcher. --read-only therefore cannot write here either.
    up_base = Path(uploads_dir) if uploads_dir else None

    def host_ok(value):
        return urlparse("//" + value).hostname in ("127.0.0.1", "localhost", "::1")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not host_ok(request.headers.get("host", "")):
            return JSONResponse(api.ApiError("bad_host", "only loopback hosts are served").to_dict(), status_code=403)
        if request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            if origin and not host_ok(urlparse(origin).netloc):
                return JSONResponse(api.ApiError("bad_origin", "cross-origin call refused").to_dict(), status_code=403)
            if not secrets.compare_digest(request.headers.get("x-plain-token", ""), token):
                return JSONResponse(api.ApiError("bad_token", "missing or wrong session token",
                                                 "reload the page served by this server").to_dict(), status_code=401)
            response = await call_next(request)
            # Cluster state is live; a cached /api/runs would make `fetched_at` lie after a back-navigation.
            response.headers["Cache-Control"] = "no-store"
            return response
        return await call_next(request)

    @app.exception_handler(api.ApiError)
    async def on_api_error(_request, exc):
        return JSONResponse(exc.to_dict(), status_code=_STATUS.get(exc.code, 500))

    @app.exception_handler(Exception)
    async def on_error(_request, exc):
        # ssh missing, key rejected, network down: report it, never a stack trace. The detail goes to
        # the terminal, not to the page, because it can carry the key path and the NetID.
        print("plain UI error: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return JSONResponse(api.ApiError("server_error", "%s (details in the terminal running this server)"
                                         % type(exc).__name__,
                                         "check that `ssh` works from this machine").to_dict(), status_code=502)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, t: str = ""):
        """The page, to whoever already has the token. NOT to whoever can reach the port.

        That distinction is nothing on a single-user laptop and everything on a shared login node,
        where every other logged-in user can reach 127.0.0.1 and this page used to hand them a
        token that authorises `POST /api/runs`. They would then submit under this NetID, into this
        person's run directory, and the audit log would say it was them.

        So a SESSION ID arrives once, in the URL the server itself printed, and is exchanged for an
        HttpOnly cookie; the redirect then takes it out of the address bar, out of the history and
        out of any `Referer`. This is Jupyter's flow, which exists for this exact situation.

        **The cookie holds the session id and never the API token,** because cookies are scoped by
        host and NOT by port, and a URL's port is not part of its "site" either, so `SameSite=Strict`
        does not stop a top-level navigation to another loopback port. On a shared node another user
        can listen on 127.0.0.1:9000, and one visit there sends them every cookie this host has set.
        With the API token in the cookie that was API access; with a session id it is one step less,
        and it is still a bearer secret, which is why `--uds` exists and is what the document
        recommends for a shared node. A port on a multi-user machine cannot be made private.
        """
        have = request.cookies.get(cookie, "")
        if t and secrets.compare_digest(t, session_id):
            # 303 and not 200: the reload, the bookmark and the shared screenshot then carry no
            # secret. Set before the redirect, so the one request that has it also plants the cookie.
            res = RedirectResponse("/", status_code=303)
            res.set_cookie(cookie, session_id, httponly=True, samesite="strict", path="/")
            return res
        if not (have and secrets.compare_digest(have, session_id)):
            return JSONResponse(
                api.ApiError("no_session", "this page needs the session link this server printed",
                             "copy the URL from the terminal that started the console. A console "
                             "on a shared machine cannot hand its session to anything that merely "
                             "reaches the port.").to_dict(),
                status_code=401, headers={"Cache-Control": "no-store"})
        html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", token)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/vendor/{name}")
    def vendor(name: str):
        """The vendored browser libraries (3Dmol.js), so the page works with no internet.

        Only a plain file name directly inside static/vendor, and only .js or .css: this is the one
        route that serves a file from disk, so it must not become a way to read the folder.
        """
        if not re.match(r"^[A-Za-z0-9._-]+\.(js|css)$", name) or ".." in name:
            return JSONResponse(api.ApiError("bad_path", "not a vendored file").to_dict(), status_code=404)
        path = STATIC / "vendor" / name
        if not path.is_file():
            return JSONResponse(api.ApiError("not_found", "%s is not vendored here" % name,
                                             "the page falls back to the CDN").to_dict(), status_code=404)
        kind = "text/css" if name.endswith(".css") else "application/javascript"
        return FileResponse(path, media_type=kind, headers={"Cache-Control": "max-age=86400"})

    @app.get("/favicon.ico")
    def favicon():
        return HTMLResponse(status_code=204)

    @app.get("/api/me")
    def me():
        return {"user": prof["ssh"]["user"], "host": prof["ssh"]["host"], "partition": prof["slurm"]["partition"],
                "runs_dir": prof["runs"]["base_dir"], "read_only": writer is None,
                "demo": bool(demo), "demo_note": demo_mod.NOTE if demo else "",
                "onsite": bool(onsite_mode)}

    @app.get("/api/tools")
    def tools():
        return api.tool_catalog()

    @app.get("/api/schema")
    def schema_all():
        """Typed parameters for every tool. Static data: no cluster call, so no cache either.

        `slurm_defaults` carries what THIS profile would actually give the job, so the Slurm fold
        shows the real values as placeholders. A hardcoded example there is read as the value in
        force, and the schema's `time` example (04:00:00) is not the frozen profile's 12:00:00.
        """
        return {"tools": schema.catalogue(), "run_fields": schema.RUN_FIELDS,
                "drivers": list(schema.DRIVERS),
                "slurm_defaults": {"gpu": prof.get("slurm", {}),
                                   "cpu": prof.get("cpu_slurm", prof.get("slurm", {}))}}

    @app.post("/api/preview")
    async def preview(request: Request):
        """Validate a parameter set and render the script it would produce. Creates nothing.

        No directory, no upload, no sbatch: `core.prepare_files(..., upload=False)` only rewrites the
        local paths to the remote ones they would be given, and `render_sbatch` is a pure function.
        The run id is provisional, because it carries the current time and the real one is taken when
        the run is actually sent.
        """
        body = await request.json()
        tool, params, overrides, label = _job_request(body)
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
            return {"ok": False, "problems": problems + [_refusal(exc, tool)]}
        uploads = [{"param": k, "local": params[k], "remote": remote[k]}
                   for k in sorted(params) if remote.get(k) != params.get(k)]
        return {"ok": True, "problems": problems, "run_id": run_id, "run_dir": run_dir,
                "uploads": uploads, "script": script, "submitted": False}

    def _cached_or_none(key, fn, ttl=None):
        """Context a plan can do without. A plan must still answer when sacct or the health check is
        unavailable; the affected check then reads `unknown`, which is not the same as a pass."""
        try:
            return cache.get(key, fn, ttl=ttl)[0]
        except (api.ApiError, PermissionError):
            return None

    @app.post("/api/runs/plan")
    async def plan_run(request: Request):
        """Everything the user must see before a job exists. Writes nothing, anywhere.

        One ssh round trip of its own (`stat`, `ls`, `df`, `squeue`, `sinfo`), plus the health and
        sacct answers this server already caches. The returned `plan_token` is the sha256 of the exact
        script; submit (step 4) re-renders and compares, so a changed field cannot ride an old token.
        """
        body = await request.json()
        tool, params, overrides, label = _job_request(body)
        problems = validate.validate(tool, params)
        if validate.errors(problems):
            return {"ok": False, "problems": problems}
        health = _cached_or_none("health", lambda: api.health(prof, transport), ttl=300)
        runs = _cached_or_none(("runs", 14), lambda: api.list_runs(prof, transport, days=14, limit=100000))
        try:
            p = planning.plan(tool, params, prof, transport, overrides=overrides, label=label,
                              health=health, runs=runs)
        except (SystemExit, KeyError) as exc:
            return {"ok": False, "problems": problems + [_refusal(exc, tool)]}
        plans.remember(p, params, overrides)
        return dict(p, problems=problems, submitted=False, can_submit=writer is not None)

    @app.post("/api/runs")
    async def create_run(request: Request):
        """Send a plan that was already shown. The only route in this kit that writes.

        It takes a `plan_token` and nothing else that matters: the tool, the parameters and the run id
        all come from the stored plan, which is the version that was reviewed. The script is then
        re-rendered from those and compared with the token, so an adapter or profile that changed in
        between is caught as well.
        """
        if writer is None:
            if demo:
                raise submitting.SubmitError("demo_mode", demo_mod.NOTE,
                                             "restart without --demo, once the cluster is reachable, to submit")
            raise submitting.SubmitError("read_only", "this console was started read-only",
                                         "restart it without --read-only to be able to submit")
        body = await request.json()
        return submitting.submit(str(body.get("plan_token") or ""), plans, prof, writer,
                                 confirm=str(body.get("confirm", "")).lower() == "true", log=log_path)

    # ------------------------------------------------- the brief, the chain, and the presets
    # Layers B, C and D. None of them is a new way to reach the cluster: a brief becomes ordinary
    # parameters, a chain becomes one ordinary plan per stage, and a preset becomes a brief plus a
    # chain. Everything still ends at `/api/chain` or `/api/runs`, both of which refuse anything
    # that was not planned and shown first.

    def _staged(params):
        """Resolve `{runs_base}` in a generated file, once, where the profile is known."""
        return brief_mod.fill_profile_paths(params, prof)

    def _no_staging(exc):
        return {"param": "target", "code": "no_staging", "severity": "error",
                "message": "%s This console was started without a staging directory, so the file "
                           "this tool is driven by cannot be written." % exc}

    @app.get("/api/brief")
    def brief_fields():
        """The brief's fields, the generators it can drive, and why the others it cannot."""
        return {"fields": brief_mod.FIELDS, "tools": list(brief_mod.TOOLS),
                "unsupported": brief_mod.UNSUPPORTED, "staging": up_base is not None}

    @app.post("/api/brief/apply")
    async def brief_apply(request: Request):
        """One brief, one tool, that tool's own spelling of it. Writes only into the staging dir.

        The notes are the point of this route as much as the parameters: the same four facts are
        spelled four different ways by four generators, and a wrong spelling does not fail, it runs
        and ignores the field.
        """
        body = await request.json()
        try:
            params, notes, problems = brief_mod.apply(body.get("brief") or {},
                                                      str(body.get("tool") or ""), staging=up_base)
        except ValueError as exc:
            return {"ok": False, "params": {}, "notes": [], "problems": [_no_staging(exc)]}
        return {"ok": not problems, "params": _staged(params), "notes": notes, "problems": problems}

    # ------------------------------------------------- the configuration section
    # A config file asked as a form instead of handed over as a path. Four routes, all gated on the
    # staging directory the way /api/files and /api/target/fetch are, and for the same reason: the
    # only thing they write is a file on THIS machine. The one remote operation is loading an
    # existing config, which goes through `structure.fetch`, read-only, so that a config kept on the
    # cluster can be the starting point without a second way of reaching it.
    #
    # The section is deliberately NOT a property of the selected tool. Two stores stand behind it,
    # both tool-independent: the brief holds the FACTS (one value, N spellings, translated per tool)
    # and `settings` holds the knobs, keyed by each field's own name, so changing generator does not
    # throw away what was typed. See plain/configs.py for why a fact is never shared raw.

    def _need_staging(what):
        if up_base is None:
            raise api.ApiError("no_staging", "this console was started without a staging directory",
                               "restart it without --read-only to %s" % what)

    @app.get("/api/config/catalogue")
    def config_catalogue(tools: str = ""):
        """Every config file, with the form it has or the reason it has none, plus the shared
        settings. `tools` narrows it to the tools in play, comma separated."""
        picked = tuple(t for t in (tools or "").split(",") if t.strip()) or None
        return dict(configs_mod.catalogue(picked), staging=up_base is not None,
                    saved=configs_mod.saved_list(up_base) if up_base else [])

    @app.post("/api/config/form")
    async def config_form(request: Request):
        """The form for one config file, filled in: defaults, then the shared settings, then the
        brief's facts, then anything already typed on the file itself.

        `brief_filled` names the fields the brief answered, so the page can show them as ANSWERED
        instead of asking the same question in a second spelling. It is read off the brief at the
        time and never off the declaration, because whether a field is answered can depend on
        WHICH one it is: a brief describes one target, so it fills row 0 of a multi-target campaign
        and says nothing about a second row you add by hand.
        """
        body = await request.json()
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

    @app.post("/api/config/load")
    async def config_load(request: Request):
        """A config file you already have, opened as that same form.

        A declared format is only claimed when it ROUND TRIPS: the file is parsed, built again and
        compared by value. One that would lose a key falls through to the derived form, which keeps
        every setting in the file as a field, so nothing is silently dropped.
        """
        body = await request.json()
        tool, param = str(body.get("tool") or ""), str(body.get("param") or "")
        if not configs_mod.builds(tool, param):
            raise api.ApiError("no_form", "%s's %s has no form in this kit" % (tool, param))
        text = body.get("text")
        if text is None:
            try:
                text, _source = structure.fetch(str(body.get("path") or ""), prof, transport,
                                                suffixes=configs_mod.LOAD_SUFFIXES)
            except structure.StructureError as exc:
                raise api.ApiError(exc.code, exc.message, exc.hint)
        try:
            return dict(configs_mod.load(tool, param, text), tool=tool, param=param,
                        fmt=configs_mod.fmt_of(tool, param), text=text)
        except ValueError as exc:
            raise api.ApiError("not_a_config", str(exc),
                               "this reads JSON and JSONL; a YAML config stays a file you supply")

    @app.post("/api/config/build")
    async def config_build(request: Request):
        """Write the file and answer with its path and its text.

        The text comes back whether or not the file was written, because the rule in this kit is
        that nothing is used before it has been shown. Nothing here reaches the cluster: the built
        file is staged exactly like a picked one, and `core.prepare_files` scp's it at submit time
        from that path, so the submit path is unchanged.
        """
        _need_staging("build a config here")
        body = await request.json()
        tool, param = str(body.get("tool") or ""), str(body.get("param") or "")
        if not configs_mod.builds(tool, param):
            raise api.ApiError("no_form", "%s's %s has no form in this kit" % (tool, param))
        fields = body.get("fields") or None
        text, problems = configs_mod.build(tool, param, body.get("values") or {}, fields)
        out = {"ok": not problems, "text": text, "problems": problems, "path": None}
        if problems:
            return out
        name = str(body.get("name") or "").strip() or "%s_%s" % (tool, param)
        staged = configs_mod.write(text, name, up_base, configs_mod.fmt_of(tool, param))
        out["path"] = _staged({param: staged["path"]})[param]
        out["name"] = staged["name"]
        # Read back rather than report what was built: `fill_profile_paths` resolves `{runs_base}`
        # INSIDE the written file, so the text built a moment ago is not the text the job will get.
        # Showing the earlier one would break the kit's own rule that nothing is used before it has
        # been shown, in the quietest way possible: by one substitution.
        out["text"] = Path(out["path"]).read_text(encoding="utf-8")
        if str(body.get("save", "")).lower() == "true":
            out["saved"] = configs_mod.saved_save(up_base, name, tool, param,
                                                  body.get("values") or {}, fields)
            out["saved_list"] = configs_mod.saved_list(up_base)
        return out

    @app.get("/api/config/saved")
    def config_saved(name: str = ""):
        """The configs kept by name, or one of them back as a form.

        Called saved CONFIGS and not presets on purpose: `plain/presets.py` already exists here and
        means a whole pipeline. These are one file, built once and reused, which is how an arm
        starts from the last one and changes two numbers.
        """
        _need_staging("save a config here")
        if not name:
            return {"saved": configs_mod.saved_list(up_base)}
        try:
            return configs_mod.saved_read(up_base, name)
        except ValueError as exc:
            raise api.ApiError("not_found", str(exc))

    @app.get("/api/chain/links")
    def chain_links():
        """Which tool can follow which, with the conversion each link performs, and the refusals.

        `why_not` matters more than `followers`: a pair that is not offered and a pair that is
        offered and quietly does nothing look identical from the form, and only one of them is safe.
        """
        return {"followers": {t: chain_mod.followers(t) for t in schema.catalogue()
                              if chain_mod.followers(t)},
                "links": [{"from": a, "to": b, "param": l.param, "note": l.note}
                          for (a, b), l in sorted(chain_mod.LINKS.items())],
                "why_not": [{"from": a, "to": b, "message": m}
                            for (a, b), m in sorted(chain_mod.WHY_NOT.items())]}

    @app.get("/api/presets")
    def preset_list():
        """Named starting points, each carrying what the pipeline it is named after does and this
        kit does not. An unavailable preset is still listed, with its reason."""
        return {"presets": presets_mod.catalogue()}

    @app.post("/api/presets/expand")
    async def preset_expand(request: Request):
        """A preset plus a brief, as stages ready to be planned. Nothing is planned here."""
        body = await request.json()
        try:
            r = presets_mod.expand(str(body.get("preset") or ""), body.get("brief") or {},
                                   staging=up_base)
        except ValueError as exc:
            return {"ok": False, "stages": [], "notes": [], "problems": [_no_staging(exc)]}
        for st in r["stages"]:
            st["params"] = _staged(st["params"])
        return r

    def _after_of(st):
        """A step's parents, as the page sends them: nothing, one index, or several.

        Several is not a curiosity, it is the AND-gate: one predictor stage per target, compared by
        the design they share. Coercing this to a single int is how a dual-target pipeline would
        quietly become a linear one that answered the first question twice.
        """
        a = st.get("after")
        if a in (None, ""):
            return None
        if isinstance(a, (list, tuple)):
            return [int(x) for x in a if str(x) != ""]
        return int(a)

    def _stage_request(body):
        """The stages of a chain, as the page sends them. Every value becomes a string, as always."""
        out = []
        for st in (body.get("stages") or []):
            st = st or {}
            out.append({
                "tool": str(st.get("tool") or ""),
                "params": {k: str(v) for k, v in (st.get("params") or {}).items() if str(v) != ""},
                "overrides": {k: str(v) for k, v in (st.get("slurm") or {}).items() if str(v) != ""},
                "after": _after_of(st),
                "root": bool(st.get("root")),
                "label": str(st.get("label") or ""),
            })
        return out

    def _step_request(body):
        """A pipeline as the page sends it: a brief, plus steps in the same shape as a chain's."""
        return {"brief": body.get("brief") or {},
                "steps": _stage_request({"stages": body.get("steps") or body.get("stages") or []})}

    # ------------------------------------------------- the pipeline composer (layer E)
    # One list of steps, each with a role, and every answer recomputed from it. There is no
    # pipeline object on the server: the page owns the list, which is what makes "undo" and "swap
    # this module" ordinary edits rather than state transitions somebody has to keep in step.

    @app.get("/api/pipeline/catalogue")
    def pipeline_catalogue():
        """What can fill each role, and the filters that can go between them.

        Health is passed through so a tool this account cannot run is marked where it would be
        picked, not after a plan fails. It is the cached health, so this route stays instant.
        """
        health = _cached_or_none("health", lambda: api.health(prof, transport), ttl=300)
        return pipeline_mod.catalogue(health=health)

    @app.post("/api/pipeline/flow")
    async def pipeline_flow(request: Request):
        """The pipeline as a graph, with the choices available at every node and gap.

        Everything the editor needs for one redraw, in one call: the nodes and edges, the problems,
        the notes saying what was filled in from the brief and why, what else could do each step's
        job, and what could be inserted in each gap. It reaches nothing and writes nothing, so the
        page may call it on every keystroke.
        """
        body = await request.json()
        req = _step_request(body)
        try:
            f = pipeline_mod.flow(req, staging=up_base)
        except ValueError as exc:
            return {"nodes": [], "edges": [], "notes": [], "ok": False,
                    "problems": [_no_staging(exc)]}
        steps = req["steps"]
        f["alternatives"] = [pipeline_mod.alternatives(steps, i) for i in range(len(steps))]
        f["inserts"] = [pipeline_mod.insertable(steps, i) for i in range(len(steps) + 1)]
        return f

    @app.post("/api/pipeline/build")
    async def pipeline_build(request: Request):
        """A pipeline, as stages ready for `/api/chain/plan`. Nothing is planned or submitted here.

        It is the same object `/api/presets/expand` returns, because a preset IS a pipeline: what
        the person edits afterwards goes down this path instead, and the two cannot drift.
        """
        body = await request.json()
        try:
            b = pipeline_mod.build(_step_request(body), staging=up_base)
        except ValueError as exc:
            return {"ok": False, "stages": [], "notes": [], "problems": [_no_staging(exc)]}
        for st in b["stages"]:
            st["params"] = _staged(st["params"])
        return b

    @app.post("/api/chain/plan")
    async def chain_plan(request: Request):
        """Plan every stage of a chain. One ssh round trip per stage, and nothing is written.

        Each stage comes back with its own plan_token, so `/api/chain` can send them in order. A
        chained stage's input does not exist yet, which is why its checks say "does not exist yet"
        instead of "missing": a check that cries about a directory stage 1 is about to create is
        noise, and noise is what gets ignored.
        """
        body = await request.json()
        stages = _stage_request(body)
        for st in stages:
            problems = validate.validate(st["tool"], st["params"]) if st["tool"] in schema.catalogue() else []
            st["problems"] = problems
        health = _cached_or_none("health", lambda: api.health(prof, transport), ttl=300)
        runs = _cached_or_none(("runs", 14), lambda: api.list_runs(prof, transport, days=14, limit=100000))
        try:
            c = chain_mod.plan_chain(stages, prof, transport, label=str(body.get("label") or "") or None,
                                     health=health, runs=runs)
        except (SystemExit, KeyError) as exc:
            return {"ok": False, "stages": [], "problems": [_refusal(exc, "the chain")]}
        for p in c["stages"]:
            plans.remember(p, p["params"], p.get("overrides") or {})
        return dict(c, can_submit=writer is not None)

    @app.post("/api/chain")
    async def chain_create(request: Request):
        """Send a chain that was already planned, in order, each stage waiting for the one before.

        The same rules as `/api/runs`, one per stage: a token names a plan that was shown, the
        script is re-rendered and compared, and an already-submitted token returns its job id rather
        than queueing a second one. What this adds is the order and `--dependency=afterok`.
        """
        if writer is None:
            if demo:
                raise submitting.SubmitError("demo_mode", demo_mod.NOTE,
                                             "restart without --demo, once the cluster is reachable, to submit")
            raise submitting.SubmitError("read_only", "this console was started read-only",
                                         "restart it without --read-only to be able to submit")
        body = await request.json()
        tokens = [str(t) for t in (body.get("plan_tokens") or [])]
        return submitting.submit_chain(tokens, plans, prof, writer,
                                       confirm=str(body.get("confirm", "")).lower() == "true",
                                       log=log_path)

    @app.get("/api/structure")
    def structure_of(path: str):
        """A structure for the picker: the text 3Dmol draws, plus the residue list it clicks.

        The file is read where it is, on this machine or on the cluster, and nothing is uploaded: a
        hotspot is written in the INPUT's own numbering, so the person must click the same numbering
        the adapter will pass on. Cached briefly because a cluster read is an ssh round trip.
        """
        try:
            val, at = cache.get(("struct", path), lambda: structure.read(path, prof, transport), ttl=120)
        except structure.StructureError as exc:
            code = {"not_found": 404, "cluster_unreachable": 502}.get(exc.code, 400)
            return JSONResponse(exc.to_dict(), status_code=code)
        return dict(val, fetched_at=at)

    @app.get("/api/health")
    def health():
        val, at = cache.get("health", lambda: api.health(prof, transport), ttl=300)
        return dict(val, fetched_at=at)

    @app.get("/api/runs")
    def runs(days: int = 14, limit: int = 200):
        # one sacct per window, sliced per request, so the page can say "latest N of TOTAL"
        val, at = cache.get(("runs", days), lambda: api.list_runs(prof, transport, days=days, limit=100000))
        return {"runs": val[:max(1, limit)], "total": len(val), "fetched_at": at}

    @app.get("/api/queue")
    def queue():
        val, at = cache.get("queue", lambda: api.queue_overview(prof, transport))
        return dict(val, fetched_at=at)

    @app.get("/api/runs/{run_id}/log")
    def log(run_id: str, lines: int = 80):
        return api.tail_log(prof, transport, run_id, lines=lines)          # never cached: a log is live

    @app.get("/api/runs/{run_id}/script")
    def script(run_id: str):
        return api.run_script(prof, transport, run_id)

    @app.get("/api/runs/{run_id}/outputs")
    def run_outputs(run_id: str):
        """Every file under the run's out/, with sizes. Read-only, one `find`.

        Cached for a minute: a finished run's outputs do not change, and a page that lists them on
        every tab click would be one ssh per click.
        """
        val, at = cache.get(("out", run_id), lambda: out_mod.listing(prof, transport, run_id), ttl=60)
        return dict(val, fetched_at=at, local_dir=str(out_mod.local_dir(run_id, out_base)))

    @app.post("/api/runs/{run_id}/fetch")
    async def run_fetch(run_id: str, request: Request):
        """Download chosen files into outputs/<run_id>/. Reads on the cluster, writes only here.

        The paths are checked against the listing this server produced, so the page cannot ask for a
        file outside that run, and the total size is refused above the limit unless `allow_big`.
        """
        if fetcher is None:
            raise api.ApiError("read_only", "this console was started without the ability to download")
        body = await request.json()
        listed, _at = cache.get(("out", run_id), lambda: out_mod.listing(prof, transport, run_id), ttl=60)
        res = out_mod.fetch(prof, run_id, listed["files"], body.get("paths") or [], fetcher,
                            allow_big=str(body.get("allow_big", "")).lower() == "true",
                            dest=out_mod.local_dir(run_id, out_base))
        cache.clear()                               # the local folder changed; metrics must re-read
        return res

    @app.get("/api/files")
    def files_staged():
        """What the file picker has staged already, newest first. Reads one local directory."""
        if up_base is None:
            return {"enabled": False, "files": [], "limit": up_mod.LIMIT}
        return {"enabled": True, "files": up_mod.listing(up_base), "limit": up_mod.LIMIT}

    @app.post("/api/files")
    async def files_stage(request: Request):
        """Stage a file the person picked in the browser, and answer with its local path.

        The body is the file's bytes, not a multipart form, and the name arrives in a header. That is
        not a shortcut: `UploadFile` needs python-multipart, a new entry in ui/requirements.txt, and a
        clone that has already written ui/.venv/.ready does NOT reinstall on `git pull`. So adding the
        obvious dependency would break this route on exactly the machines that updated. Raw body, no
        dependency, nothing to reinstall.

        Nothing here reaches the cluster. The file is copied into a local staging directory and its
        path goes into the same text field somebody would otherwise have typed, so the submit path is
        unchanged: `core.prepare_files` still does the scp, at submit time, from that path.
        """
        if up_base is None:
            raise api.ApiError("no_staging", "this console was started without a staging directory",
                               "restart it without --read-only to pick files")
        buf = bytearray()
        async for chunk in request.stream():
            buf += chunk
            # Checked while reading. The cap is the memory ceiling for one pick, on loopback, for one
            # person: buffering that much is the price of having one implementation of the limit, the
            # naming and the cleanup, in plain/uploads.py, where a test can reach it without HTTP.
            if len(buf) > up_mod.LIMIT:
                raise api.ApiError("too_big", "that file is over %d MB" % (up_mod.LIMIT // (1024 * 1024)),
                                   "give the cluster path in the field instead: a remote absolute "
                                   "path is passed through and never uploaded")
        try:
            return up_mod.save([bytes(buf)], request.headers.get("x-plain-filename", ""), up_base)
        except up_mod.TooBig as exc:
            raise api.ApiError("too_big", str(exc))
        except ValueError as exc:
            raise api.ApiError("empty_file", str(exc))

    @app.post("/api/target/fetch")
    async def target_fetch(request: Request):
        """Download a target by its accession and stage it, so a campaign can start from an id.

        This is the one route that reaches the internet, and it reaches exactly two public
        databases (see plain/pdbfetch.py). It sends an accession and a generic client name: no
        NetID, no path, no file, nothing about this machine or what is being designed.

        It is gated on the staging directory, not on the writer, for the same reason the file
        picker is: the only thing it writes is a file on THIS computer, inside the kit. A
        --read-only console has no staging directory, so this refuses there too, and a demo
        console does, because trying the interface out is most of what a demo is for. Nothing
        here touches the cluster, and the file it leaves behind is the same kind of local path
        somebody would have typed by hand.
        """
        if up_base is None:
            raise api.ApiError("no_staging", "this console was started without a staging directory",
                               "restart it without --read-only to fetch a target")
        body = await request.json()
        try:
            return pdbfetch.fetch(str(body.get("id") or ""), up_base)
        except pdbfetch.FetchError as exc:
            raise api.ApiError(exc.code, exc.message, exc.hint)
        except up_mod.TooBig as exc:
            raise api.ApiError("too_big", str(exc))

    @app.get("/api/runs/{run_id}/metrics")
    def run_metrics(run_id: str):
        """Parse what has been downloaded for this run. Local files only, no cluster call."""
        api._run_dir(prof, run_id)                  # validates the id before it becomes a path
        folder = out_mod.local_dir(run_id, out_base)
        if not folder.is_dir():
            return {"run_id": run_id, "downloaded": False, "sequences": [], "scored": [], "tables": [],
                    "columns": [], "message": "nothing downloaded for this run yet"}
        return dict(metrics.collect(folder), run_id=run_id, downloaded=True, dir=str(folder))

    @app.get("/api/runs/{run_id}/rerun")
    def run_rerun(run_id: str):
        """The parameters a past run was given, from the plain.json its submit wrote."""
        return submitting.rerun_spec(prof, transport, run_id)

    @app.post("/api/runs/{run_id}/cancel")
    async def run_cancel(run_id: str, request: Request):
        """scancel a job of this user's. The id comes from the body and is checked against squeue."""
        if writer is None:
            if demo:
                raise submitting.SubmitError("demo_mode", demo_mod.NOTE,
                                             "a fixture job has nothing to cancel")
            raise submitting.SubmitError("read_only", "this console was started read-only",
                                         "restart it without --read-only to be able to cancel")
        body = await request.json()
        api._run_dir(prof, run_id)                  # the run id must still be a valid one
        res = submitting.cancel(str(body.get("job_id") or ""), prof, transport, writer, log=log_path,
                                run_id=run_id)
        cache.clear()                               # the queue and the run list both just changed
        return res

    @app.post("/api/refresh")
    def refresh():
        cache.clear()
        return {"ok": True}

    return app


def uds_dir_problem(mode, posix=True, is_link=False, owner=None, me=None):
    """Is this directory fit to hold the console's socket? The pure half of `--uds`.

    Pure on purpose: this directory IS the guarantee that another user cannot reach the socket, so
    the rule deserves to be checkable without a filesystem and without the platform being patched.
    Windows has no such mode, and there `posix=False` says the question does not apply rather than
    pretending the answer is yes.

    THE MODE ALONE IS NOT ENOUGH, which is what the third review round caught. `/tmp` is
    world-writable and a uid is public (`id <netid>`), so another user can create
    `/tmp/plain-console-<your uid>` FIRST, owned by them, at mode 0700. A mode-only check approves
    that, and the socket then lives in a directory they control: they unlink it, bind their own, and
    the `ssh -L` on the other end forwards into their socket instead. So ownership is checked, and a
    symlink is refused outright, since `mkdir(exist_ok=True)` succeeds on a symlink to a directory
    and every later check would then be describing somebody else's directory.
    """
    if not posix:
        return None
    if is_link:
        return ("its directory is a symbolic link, so what it points at is somebody else's to "
                "change. Point --uds at a real directory.")
    if owner is not None and me is not None and owner != me:
        return ("its directory belongs to uid %d and not to you (uid %d), so that user controls "
                "the socket. Somebody may have created it before this console did; point --uds "
                "somewhere only you can write, or remove it." % (owner, me))
    if mode & 0o077:
        return ("its directory is mode %o, so somebody else can reach the socket. Point --uds "
                "somewhere only you can enter." % mode)
    return None


def _verify_existing_uds_dir(p, d, posix, me):
    """The socket directory was already there, so it may not be ours. Look before touching it.

    Reached only from `prepare_uds`, when `os.mkdir` says the directory exists. NOTHING here is
    modified before it has been inspected, and the one modification happens on a FILE DESCRIPTOR
    rather than on a path: a path can be swapped between the check and the act, a descriptor
    cannot. `O_NOFOLLOW` refuses a symlink in the open itself, which is the atomic version of the
    lstat above it.
    """
    import stat
    if not posix:
        # There is no mode and no uid to check here, which is what `uds_dir_problem(posix=False)`
        # already says, and Windows cannot open a directory as a descriptor at all: the O_NOFOLLOW
        # open below fails with EACCES on every existing directory. Measured, by a test that went
        # red. Nothing reaches a real socket on this platform anyway, since main refuses one.
        return
    # lstat first, so a symlink is reported AS a symlink and the message names the cause. The
    # O_NOFOLLOW open below would also refuse it, with a far worse sentence.
    st = os.lstat(str(d))
    if stat.S_ISLNK(st.st_mode):
        raise SystemExit("refusing to serve on %s: %s" % (
            p, uds_dir_problem(0o700, posix=True, is_link=True)))

    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(d), flags)
    except OSError as e:
        raise SystemExit("refusing to serve on %s: cannot open %s without following a link (%s)"
                         % (p, d, e))
    try:
        st = os.fstat(fd)
        owner = st.st_uid if posix else None
        bad = uds_dir_problem(stat.S_IMODE(st.st_mode), posix=posix, owner=owner, me=me)
        if bad and owner is not None and me is not None and owner == me:
            # Ours, and not a link, both now established. So the mode is ours to correct, and
            # fchmod acts on the descriptor we already checked. This is the leftover case: a
            # directory an older version of this code made before it set the mode.
            os.fchmod(fd, 0o700)
            bad = uds_dir_problem(stat.S_IMODE(os.fstat(fd).st_mode), posix=posix,
                                  owner=owner, me=me)
        if bad:
            raise SystemExit("refusing to serve on %s: %s" % (p, bad))
    finally:
        os.close(fd)


def prepare_uds(path):
    """Resolve the socket path and make its directory enterable by nobody else.

    The DIRECTORY is what carries the guarantee, not the socket file: a socket's own mode is not
    honoured on every platform, while `0o700` on the directory above it means another user cannot
    reach the name at all. Kernel-enforced, so unlike a token it cannot leak.

    A bare file name is put under `$XDG_RUNTIME_DIR`, else `/tmp`, in a per-uid directory. A
    relative name with a directory part is REFUSED, so that the directory holding the socket is
    always the single one this function creates and checks. `/tmp` and not the home directory on purpose: a home on a networked filesystem
    (GPFS or NFS, which is what `/hpc/home` is) cannot always host a Unix socket, while `/tmp` is
    node-local, and a socket only ever needs to be reachable from the node that is serving it.

    Creates the directory ATOMICALLY at `0o700` and only inspects it when that says it already
    exists, which is `_verify_existing_uds_dir` below. Order, not the checks themselves, is what
    makes this safe: an earlier version made the directory, chmod'ed it, and THEN looked for a
    symlink, and `os.chmod` follows symlinks.

    Refuses rather than fixes a directory that is a symlink or belongs to another uid. The one
    thing it does repair is the mode of a directory already established to be its own, and it
    repairs it through a file descriptor rather than a path.
    """
    posix = os.name != "nt"
    me = os.getuid() if hasattr(os, "getuid") else None
    p = Path(path)
    if not p.is_absolute():
        # A BARE NAME, with no directory part. Otherwise `sub/dir/console.sock` would need
        # `/tmp/plain-console-<uid>` and `/tmp/plain-console-<uid>/sub` created as PARENTS, which
        # means created without the checks below and, worse, created through a symlink: the name is
        # predictable, so another user pre-creates it pointing into a tree they own, `mkdir` with
        # exist_ok follows it in silence, and the socket's directory lands inside their tree. They
        # cannot enter our 0700 directory, but they own its parent, so they can replace the whole
        # entry. That is the same MITM as the chmod one, re-entered through a path separator.
        #
        # Refusing the input removes the class. Verifying each component would work too and would
        # mean a second place to get this right.
        # `p.name != str(p)` was the first version of this and it is WRONG: pathlib gives
        # `Path("..").name == ".."`, so `..` passed as a bare name and the socket path became
        # `<base>/plain-console-<uid>/..`, which is `<base>` itself. A later check happened to
        # refuse it, by luck rather than by design. Measured in the interpreter, not reasoned about.
        if len(p.parts) != 1 or p.parts[0] in (".", ".."):
            raise SystemExit(
                "refusing to serve on %s: a relative --uds has to be a bare file name with no "
                "directory part, so that the directory holding the socket is the one this creates "
                "and checks. Give an absolute path to put it somewhere else." % path)
        base = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp")
        p = base / ("plain-console-%s" % (me if me is not None else "u")) / p
    d = p.parent

    # CREATE IT ATOMICALLY, and inspect only if that fails. The previous order was mkdir, chmod,
    # then check for a symlink, and `os.chmod` FOLLOWS SYMLINKS, so the chmod ran before the check
    # that would have refused it. Symlink /tmp/plain-console-<uid> at a group-shared directory this
    # user owns, and the chmod SUCCEEDS and takes it to 0700, locking the rest of the lab out of it.
    # Not a privilege escalation, which is why it is easy to wave off, and on /hpc/group it is the
    # more likely harm. os.mkdir with a mode cannot follow a link and cannot land on a directory
    # that already exists, so when it succeeds there is nothing left to verify.
    try:
        os.mkdir(str(d), 0o700)
    except FileExistsError:
        _verify_existing_uds_dir(p, d, posix, me)
    except FileNotFoundError:
        # An absolute --uds whose parent does not exist. This creates and checks ONE directory, the
        # one that holds the socket, and will not build a tree of parents it cannot vouch for.
        raise SystemExit("refusing to serve on %s: %s does not exist. This creates the directory "
                         "that holds the socket, and checks it, but it will not build parents it "
                         "cannot vouch for. Create %s yourself." % (p, d.parent, d.parent))
    if p.is_symlink():
        raise SystemExit("refusing to serve on %s: it is a symbolic link" % p)
    if p.exists():
        # A leftover from a console that was killed. Our own socket, by path, inside a directory
        # this function has just proved we own and nobody else can enter.
        if not p.is_socket():
            raise SystemExit("refusing to serve on %s: it exists and is not a socket" % p)
        p.unlink()
    return str(p)


def build_parser():
    """The CLI as an object, so a test can ask what it takes instead of starting a server.

    Same reason `launch.build_parser()` exists: the alternative is a test that keeps its own copy of
    the flag list, which is a copy that goes stale without failing.
    """
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", help="profile JSON (default: cluster_profile.json)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--read-only", action="store_true",
                    help="serve without the ability to submit at all (no writer is created)")
    ap.add_argument("--onsite", action="store_true",
                    help="this machine IS the cluster: run every command locally instead of over "
                         "ssh. For a console served from a cluster node and reached through an ssh "
                         "tunnel or Open OnDemand. Refuses to start where there is no Slurm")
    ap.add_argument("--uds", metavar="PATH", default=None,
                    help="serve on a Unix socket instead of a TCP port, in a directory only you can "
                         "enter. The only way to be private on a shared machine: other users are "
                         "refused by the kernel rather than by a secret. Reach it with "
                         "`ssh -L 8765:PATH you@host`. Linux and macOS only")
    ap.add_argument("--onsite-tcp", action="store_true",
                    help="with --onsite, serve on a TCP port instead of a Unix socket. Every other "
                         "user of that machine can then reach the port, so only use it where that "
                         "is acceptable or where something must proxy the port (Open OnDemand)")
    ap.add_argument("--demo", action="store_true",
                    help="no cluster at all: every cluster answer is fixture data and nothing can be "
                         "submitted. For trying the interface out before it is pointed at a cluster")
    return ap


def main():
    ap = build_parser()
    a = ap.parse_args()
    if a.onsite and a.demo:
        ap.error("--onsite and --demo are opposites: one runs the real commands here, the other "
                 "runs none at all")
    if a.onsite_tcp and not a.onsite:
        ap.error("--onsite-tcp only means anything with --onsite")
    import uvicorn
    # A demo must start on a machine that has never been set up: `cluster_profile.json` is written by
    # the setup, and refusing to start without one would shut the door on the person most likely to
    # want a look first. demo.profile falls back to the shared site_profile with its placeholders.
    prof = demo_mod.profile(a.profile) if a.demo else core.load_profile(a.profile)
    token = secrets.token_urlsafe(24)
    # Reading and writing use different objects on purpose: everything the page reads goes through a
    # transport that refuses every write verb, and the one route that writes cannot borrow it.
    # In demo mode no ssh object of either kind is constructed: not a writer, and not even a reader.
    # A refusal here is a SENTENCE and not a traceback. `LocalTransport` raising where there is no
    # Slurm is the guard working, so the one thing that must not happen is it reaching the person as
    # a stack trace: that is how the second machine's real failure went unread for three attempts.
    try:
        writer = None if (a.read_only or a.demo) else (
            onsite.LocalWriter(prof) if a.onsite else submitting.SshWriter(prof))
    except RuntimeError as e:
        ap.error(str(e))
    # Downloading is reading, so a read-only console still gets a fetcher. Staging a picked file
    # is a local WRITE, inside the kit, so a read-only console does not get a staging directory
    # and its file picker refuses: --read-only means this console changes nothing, here included.
    # Demo mode does stage, in its own directory, because the file picker is one of the things
    # somebody trying this out most needs to try.
    if a.demo:
        # Both local directories are the demo's own. A fixture download named after today's date and
        # a real tool, sitting among real downloads, is the kind of thing nobody untangles later.
        reader, fetcher = demo_mod.DemoTransport(prof), demo_mod.DemoFetcher()
        up_dir, out_dir = demo_mod.staging_dir(), demo_mod.outputs_dir()
    elif a.onsite:
        # The SAME ReadOnlyTransport wraps it, which is the point of the guard living in a wrapper:
        # the allowlist and the deny-regex do not care what they are wrapping, so onsite mode does
        # not get a weaker read path. `uploads/` is still this kit's directory, and staging a picked
        # file is still a local write; it is simply no longer followed by an scp.
        try:
            reader = ReadOnlyTransport(onsite.LocalTransport(prof))
        except RuntimeError as e:
            ap.error(str(e))
        fetcher = onsite.LocalFetcher(prof)
        up_dir, out_dir = (None if a.read_only else ROOT / "uploads"), None
    else:
        reader, fetcher = ReadOnlyTransport(SshTransport(prof)), out_mod.SshFetcher(prof)
        up_dir, out_dir = (None if a.read_only else ROOT / "uploads"), None
    app = create_app(prof, reader, token, writer=writer, fetcher=fetcher,
                     uploads_dir=up_dir, outputs_dir=out_dir, demo=a.demo, onsite_mode=a.onsite,
                     cookie=cookie_name(a.port))
    # Decided HERE, below the transport, and not at the top of main: the transport is what refuses
    # a machine with no Slurm, and on a laptop "this is not the cluster" is the useful sentence
    # while "this machine has no Unix sockets" is true and beside the point.
    #
    # Onsite means "this machine is the cluster", so it is shared with everyone else logged into it
    # and a TCP port there is reachable by all of them. A Unix socket in a directory only this user
    # can enter is refused to them BY THE KERNEL, so the socket is the default and the port is what
    # you opt into. This was the other way round for one commit, on the grounds that the bind could
    # not be verified on Windows; but onsite cannot start without Slurm, so it never runs on
    # Windows, and that reason never applied to this mode.
    uds = a.uds
    if a.onsite and not uds and not a.onsite_tcp:
        uds = "console.sock"
    if uds and not hasattr(socket, "AF_UNIX"):
        ap.error("this machine has no Unix sockets, so a socket cannot be used here. A cluster node "
                 "has them; if you are testing elsewhere, --onsite-tcp serves a port instead, and "
                 "says who can reach it.")

    url = "http://127.0.0.1:%d/" % a.port
    # The link carries the SESSION ID, never the API token. So the token is in no URL, no cookie,
    # no shell history, no argv and no redirected log; it exists only in the page's own markup.
    session_url = url + "?t=" + app.state.session_id
    if a.demo:
        print("plain UI in DEMO MODE: %s\n%s" % (demo_mod.NOTE, url))
    else:
        print("plain UI%s for %s@%s%s\n%s" % (" (read-only)" if a.read_only else "",
                                              prof["ssh"]["user"], prof["ssh"]["host"],
                                              " (ONSITE: commands run here, not over ssh)"
                                              if a.onsite else "", url))
    print("open this exact link (`/` on its own answers 401 by design):\n%s" % session_url)

    # A browser is never launched in onsite mode. Two reasons and both are plain: a login node has
    # no desktop browser to launch, and `webbrowser.open` puts the URL in a CHILD PROCESS'S ARGV,
    # which on a multi-user host every other user can read out of /proc. Printing it leaves it in
    # this person's own terminal instead.
    if not (a.no_browser or a.onsite or uds):
        threading.Timer(1.0, lambda: webbrowser.open(session_url)).start()
    elif a.onsite:
        print("no browser is launched in onsite mode: the link would land in a child process's "
              "argv, which other users of a shared node can read. Copy the line above.")

    if uds:
        sock = prepare_uds(uds)
        print("serving on the Unix socket %s and on NO port.\n"
              "  other users are refused by the kernel, not by a secret, which is the only way to "
              "be private on a shared machine.\n"
              "  reach it from your own machine with:  ssh -L %d:%s %s@%s\n"
              "  then open the link above."
              % (sock, a.port, sock, prof["ssh"]["user"], prof["ssh"]["host"]))
        uvicorn.run(app, uds=sock, log_level="warning")
    else:
        if a.onsite:
            print("NOTE: --onsite-tcp means this is a TCP port on a machine you are sharing. Every "
                  "other user on this node can reach it, and the session link and the cookie are "
                  "then the only thing between them and this console. Drop --onsite-tcp to use a "
                  "Unix socket, which they cannot reach at all. See docs/ONSITE_CONSOLE.md.")
        uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()

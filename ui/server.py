"""Local web server for the plain toolbox. READ-ONLY for now (step 1 of docs/UI_PLAN.md).

    ui/.venv/Scripts/python ui/server.py            # Windows;  ui/.venv/bin/python on Linux or macOS
    python ui/server.py --port 8765 --no-browser

Binds to 127.0.0.1 only. Every /api call needs the per-session token that this server embeds in the page it
serves, and the Host and Origin headers must be loopback, so another web page open in the same browser
can neither read the token nor trigger a call. The transport is ReadOnlyTransport: this process cannot
submit, cancel or write on the cluster even if a route asked it to.
"""
import argparse
import secrets
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, Request                                    # noqa: E402
from fastapi.responses import HTMLResponse, JSONResponse                # noqa: E402

from plain import api, core                                             # noqa: E402
from plain.transport import ReadOnlyTransport, SshTransport             # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
LOOPBACK = ("127.0.0.1", "localhost", "[::1]", "::1")
_STATUS = {"bad_run_id": 400, "cluster_unreachable": 502, "sacct_failed": 502, "squeue_failed": 502}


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


def create_app(prof, transport, token, ttl=30):
    app = FastAPI(title="plain", docs_url=None, redoc_url=None, openapi_url=None)
    cache = TtlCache(ttl)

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
    def index():
        html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", token)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/favicon.ico")
    def favicon():
        return HTMLResponse(status_code=204)

    @app.get("/api/me")
    def me():
        return {"user": prof["ssh"]["user"], "host": prof["ssh"]["host"], "partition": prof["slurm"]["partition"],
                "runs_dir": prof["runs"]["base_dir"], "read_only": True}

    @app.get("/api/tools")
    def tools():
        return api.tool_catalog()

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

    @app.post("/api/refresh")
    def refresh():
        cache.clear()
        return {"ok": True}

    return app


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", help="profile JSON (default: cluster_profile.json)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    import uvicorn
    prof = core.load_profile(a.profile)
    token = secrets.token_urlsafe(24)
    app = create_app(prof, ReadOnlyTransport(SshTransport(prof)), token)
    url = "http://127.0.0.1:%d/" % a.port
    print("plain UI (read-only) for %s@%s\n%s" % (prof["ssh"]["user"], prof["ssh"]["host"], url))
    if not a.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()

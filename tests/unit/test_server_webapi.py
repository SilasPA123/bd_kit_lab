"""The console and the static page answer the same routes, so there must be one implementation.

This is the drift guard for `plain/webapi.py`, and it is the same kind of test as the one that pins
`brief.apply` and `configs.build` emitting identical bytes. The failure it exists to catch is quiet:
a handler edited here and not there means the console and the static page generate DIFFERENT
scripts from the same form, and both look right.

It is derived rather than listed. The console's route table is read by AST and each handler is
classified by whether it mentions a transport, a writer or a fetcher, so a new route joins the
measurement by existing.
"""
import ast
import io
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
import sys
sys.path.insert(0, str(ROOT))
from plain import webapi                                                       # noqa: E402

#: Names that mean a handler reaches the cluster. The three seams, plus the two local aliases the
#: console uses for them.
SEAMS = {"transport", "writer", "fetcher", "tr", "wr", "submit", "outputs"}

#: Pure routes that are deliberately NOT in `webapi`, each with the reason. Two kinds:
#:
#:   the server being a server   `/`, the favicon, the vendored viewer and the Host middleware.
#:                               A static host serves those files itself, so there is nothing to
#:                               share.
#:   the browser doing it itself `/api/files` is a local file picker, which in a page is the File
#:                               API and not a route; `/api/target/fetch` pulls a PDB by accession,
#:                               which a page fetches directly; `/api/refresh` clears a cache that
#:                               only a long-lived server has; `/metrics` reads a run already
#:                               downloaded to the machine the server is on.
#:
#: There is no third bucket. `/api/pipeline/build` and `/api/pipeline/flow` were the honest
#: backlog named here until 2026-12-14, when they moved into webapi with the request shapers they
#: use; `BACKLOG` is kept, empty, so finishing it is visible in this file rather than being a
#: deletion nobody sees in a diff.
NOT_SHARED = {
    ("GET", "/"),
    ("GET", "/favicon.ico"),
    ("GET", "/vendor/{name}"),
    ("MIDDLEWARE", "http"),
    ("GET", "/api/files"),
    ("POST", "/api/files"),
    ("POST", "/api/refresh"),
    ("POST", "/api/target/fetch"),
    ("GET", "/api/runs/{run_id}/metrics"),
}

#: Routes that are backlog rather than by design. Empty since 2026-12-14. It stays as a named set
#: because an empty one asserted empty is a claim, while no set at all is a silence.
BACKLOG = frozenset()

#: What was in it, so the test below asserts the move instead of merely asserting nothing.
WAS_BACKLOG = {("POST", "/api/pipeline/build"), ("POST", "/api/pipeline/flow")}


def route_table():
    """(pure, cluster, delegated) sets of (METHOD, path), read off the console by AST."""
    tree = ast.parse(io.open(ROOT / "ui" / "server.py", encoding="utf-8").read())
    pure, cluster, delegated = set(), set(), set()
    for top in ast.walk(tree):
        if not (isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef))
                and top.name == "create_app"):
            continue
        for n in top.body:
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            routes = [(d.func.attr.upper(), d.args[0].value) for d in n.decorator_list
                      if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                      and isinstance(d.func.value, ast.Name) and d.func.value.id == "app"
                      and d.args and isinstance(d.args[0], ast.Constant)]
            if not routes:
                continue
            names = {x.id for x in ast.walk(n) if isinstance(x, ast.Name)}
            for r in routes:
                (cluster if names & SEAMS else pure).add(r)
                if "webapi" in names:
                    delegated.add(r)
        break
    return pure, cluster, delegated


class OneImplementationTests(unittest.TestCase):

    def test_every_route_webapi_claims_is_actually_delegated_to_it(self):
        """The direction that matters most: a route listed in `webapi.ROUTES` but still answered by
        a body here is two implementations, and the static page would use the other one."""
        _pure, _cluster, delegated = route_table()
        self.assertEqual(set(webapi.ROUTES), delegated)

    def test_no_delegated_handler_kept_a_body(self):
        """A delegation beside leftover logic is the drift this is meant to prevent, so each one is
        a docstring and a single return."""
        tree = ast.parse(io.open(ROOT / "ui" / "server.py", encoding="utf-8").read())
        for top in ast.walk(tree):
            if not (isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and top.name == "create_app"):
                continue
            for n in top.body:
                if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if "webapi" not in {x.id for x in ast.walk(n) if isinstance(x, ast.Name)}:
                    continue
                body = [st for st in n.body
                        if not (isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant))]
                with self.subTest(n.name):
                    self.assertEqual(1, len(body), "%s kept logic beside the delegation" % n.name)
                    self.assertIsInstance(body[0], ast.Return)
            break

    def test_the_uncovered_pure_routes_are_exactly_the_ones_named_here(self):
        """Derived, so a new pure route fails this test until somebody decides which side it is on.
        That decision is the whole point: a generation route that stays here is one the static page
        silently cannot answer."""
        pure, _cluster, _delegated = route_table()
        self.assertEqual(NOT_SHARED, pure - set(webapi.ROUTES))

    def test_the_backlog_is_empty_and_what_was_in_it_is_delegated(self):
        """The two generation routes that used to be listed as backlog are now answered from
        webapi, and the console delegates them. Asserted both ways round on purpose: a route can be
        in `webapi.ROUTES` and still have a handler here that ignores it, which is the quiet way
        this would come back."""
        self.assertEqual(frozenset(), BACKLOG)
        self.assertEqual(set(), WAS_BACKLOG & NOT_SHARED)
        self.assertTrue(WAS_BACKLOG <= set(webapi.ROUTES), "webapi stopped answering them")
        _pure, _cluster, delegated = route_table()
        self.assertTrue(WAS_BACKLOG <= delegated, "the console stopped delegating them")

    def test_a_cluster_route_is_not_in_webapi_even_by_accident(self):
        """The line is the three seams. A route needing one cannot be answered by a page, so it
        must never appear in the shared module, and the count is pinned because it moving is
        either progress or a mistake and both deserve a diff."""
        _pure, cluster, _d = route_table()
        self.assertEqual(set(), cluster & set(webapi.ROUTES))
        self.assertEqual(17, len(cluster), "the cluster-bound route count moved")

    def test_the_split_is_still_roughly_half(self):
        """The measurement the whole static-page idea rests on: most of the console does not need a
        cluster. Stated as a number so a drift in either direction is visible.

        24 and not 23 since 2026-12-15: `POST /api/package/build` writes a run package, which is
        the handover to a machine that has the ssh key and therefore reaches no cluster itself.
        """
        pure, cluster, _d = route_table()
        self.assertEqual(24, len(pure))
        self.assertEqual(41, len(pure) + len(cluster))


if __name__ == "__main__":
    unittest.main()

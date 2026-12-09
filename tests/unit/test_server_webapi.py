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
#: And two that are neither, and are the honest backlog:
#:
#:   /api/pipeline/build, /api/pipeline/flow   real generation routes, and they belong in webapi.
#:                               They are listed here so the gap is a fact in a test instead of
#:                               something a reader has to notice.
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
    ("POST", "/api/pipeline/build"),
    ("POST", "/api/pipeline/flow"),
}

#: The two above that are backlog rather than by design, named separately so finishing them is a
#: one-line change here and not a rewrite of the comment above.
BACKLOG = {("POST", "/api/pipeline/build"), ("POST", "/api/pipeline/flow")}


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

    def test_the_backlog_is_named_and_is_two_routes(self):
        """`pipeline/build` and `pipeline/flow` generate and belong in webapi. Pinned so that
        finishing them has to come back here, and so the gap is not something a reader has to
        notice on their own."""
        self.assertEqual(2, len(BACKLOG))
        self.assertTrue(BACKLOG <= NOT_SHARED)
        pure, _c, _d = route_table()
        self.assertTrue(BACKLOG <= pure, "the backlog routes stopped being cluster-free")

    def test_a_cluster_route_is_not_in_webapi_even_by_accident(self):
        """The line is the three seams. A route needing one cannot be answered by a page, so it
        must never appear in the shared module, and the count is pinned because it moving is
        either progress or a mistake and both deserve a diff."""
        _pure, cluster, _d = route_table()
        self.assertEqual(set(), cluster & set(webapi.ROUTES))
        self.assertEqual(17, len(cluster), "the cluster-bound route count moved")

    def test_the_split_is_still_roughly_half(self):
        """The measurement the whole static-page idea rests on: most of the console does not need a
        cluster. Stated as a number so a drift in either direction is visible."""
        pure, cluster, _d = route_table()
        self.assertEqual(23, len(pure))
        self.assertEqual(40, len(pure) + len(cluster))


if __name__ == "__main__":
    unittest.main()

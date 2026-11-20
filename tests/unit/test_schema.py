"""The parameter schema must describe exactly what the adapters read, and nothing it says may change a job.

Three properties are checked, and each one fails for a different kind of mistake:

1. `test_schema_matches_what_adapters_read` parses adapters.py and collects every `p.get("x")`,
   `p["x"]` and `_req(p, "x", ...)`, following the module-level helpers each adapter calls. A
   parameter an adapter reads but the schema does not describe would be invisible in a generated
   form, which is how a GUI silently loses a quarter of a tool's functionality. A parameter the
   schema invents would show a field that does nothing.
2. `test_declared_defaults_are_the_adapters_defaults` renders the sbatch twice for every snapshot
   case: once as it is, once with one more parameter set to the default the schema states. The two
   must be byte-identical. This is what keeps the defaults in one place: the adapters keep theirs,
   and this test proves the schema repeats them faithfully instead of inventing a second set.
3. The structural tests keep `upload` in step with FILE_PARAMS, and keep every schema entry
   JSON-serialisable, because `ui/` serves it over HTTP.

No cluster and no ssh: rendering is a pure function.
"""
import ast
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from plain import chain, schema                                                  # noqa: E402
from plain.adapters import ADAPTERS                                       # noqa: E402
from plain.registry import REGISTRY                                       # noqa: E402

from test_render_snapshots import CASES, _render                          # noqa: E402

ADAPTERS_SRC = ROOT / "plain" / "adapters.py"


def _loop_constants(node):
    """{loop variable: {possible string values}} for `for x in ("a", "b")` and the tuple-unpacking form.

    Several adapters read parameters through a loop variable (`for key, flag in (("seed", "--seed"),
    ...): p.get(key)`), so a scan that only understands a literal `p.get("seed")` misses them. The
    position in the unpacking matters: in `("--residues", "residues")` only the second element is a
    parameter name.
    """
    out = {}
    for n in ast.walk(node):
        if not isinstance(n, ast.For) or not isinstance(n.iter, (ast.Tuple, ast.List)):
            continue
        items = n.iter.elts
        if isinstance(n.target, ast.Name):
            vals = {e.value for e in items if isinstance(e, ast.Constant) and isinstance(e.value, str)}
            if vals:
                out.setdefault(n.target.id, set()).update(vals)
        elif isinstance(n.target, ast.Tuple):
            for i, tgt in enumerate(n.target.elts):
                if not isinstance(tgt, ast.Name):
                    continue
                vals = set()
                for e in items:
                    if isinstance(e, (ast.Tuple, ast.List)) and len(e.elts) > i:
                        el = e.elts[i]
                        if isinstance(el, ast.Constant) and isinstance(el.value, str):
                            vals.add(el.value)
                if vals:
                    out.setdefault(tgt.id, set()).update(vals)
    return out


def _reads_of_p(node):
    """Parameter names this function body reads out of `p`."""
    names = set()
    loops = _loop_constants(node)
    for n in ast.walk(node):
        # p.get(key) / p[key] where key is a loop variable over string constants
        if isinstance(n, ast.Call):
            f = n.func
            if (isinstance(f, ast.Attribute) and f.attr == "get" and isinstance(f.value, ast.Name)
                    and f.value.id == "p" and n.args and isinstance(n.args[0], ast.Name)):
                names |= loops.get(n.args[0].id, set())
        if (isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id == "p"
                and isinstance(n.slice, ast.Name)):
            names |= loops.get(n.slice.id, set())
        if isinstance(n, ast.Call):
            f = n.func
            # p.get("x") / p.get("x", default)
            if (isinstance(f, ast.Attribute) and f.attr == "get" and isinstance(f.value, ast.Name)
                    and f.value.id == "p" and n.args and isinstance(n.args[0], ast.Constant)):
                names.add(n.args[0].value)
            # _req(p, "x", "tool")
            if (isinstance(f, ast.Name) and f.id == "_req" and len(n.args) >= 2
                    and isinstance(n.args[0], ast.Name) and n.args[0].id == "p"
                    and isinstance(n.args[1], ast.Constant)):
                names.add(n.args[1].value)
        # p["x"]
        if (isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id == "p"
                and isinstance(n.slice, ast.Constant)):
            names.add(n.slice.value)
    return names


def _calls(node, known):
    return {n.func.id for n in ast.walk(node)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in known}


def _params_read_per_tool():
    """{tool: {param, ...}} for every adapter, following the helpers it calls."""
    mod = ast.parse(ADAPTERS_SRC.read_text(encoding="utf-8"))
    funcs = {n.name: n for n in mod.body if isinstance(n, ast.FunctionDef)}
    direct = {name: _reads_of_p(n) for name, n in funcs.items()}
    calls = {name: _calls(n, set(funcs)) for name, n in funcs.items()}
    # `raygun.PRECHECK = _raygun_precheck` is a reference, not a call, so attribute it by hand.
    for n in mod.body:
        if (isinstance(n, ast.Assign) and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Attribute) and n.targets[0].attr in ("PRECHECK",)
                and isinstance(n.targets[0].value, ast.Name) and isinstance(n.value, ast.Name)):
            calls.setdefault(n.targets[0].value.id, set()).add(n.value.id)

    def closure(name, seen=None):
        seen = seen or set()
        if name in seen:
            return set()
        seen.add(name)
        out = set(direct.get(name, ()))
        for callee in calls.get(name, ()):
            out |= closure(callee, seen)
        return out

    return {tool: closure(tool) for tool in ADAPTERS}


READS = _params_read_per_tool()

# Parameters the scan finds because `rfd4`, `rfd4_search` and `rfd4_evaluate` share one set of
# helpers, but which this particular tool can never reach: the branch that reads them belongs to
# another tool. They are deliberately absent from the schema, so no form offers a dead field.
UNREACHABLE = {
    "rfd4": {"preset"},                                         # only read when search=True
    "rfd4_search": {"fraction", "t_backbone", "t_latent",       # only read when mode=partial
                    "tsr_k"},                                   # only read when mode=inverse_folding
}


class SchemaAgreement(unittest.TestCase):
    def test_every_adapter_has_a_schema(self):
        self.assertFalse(sorted(set(ADAPTERS) - set(schema.SCHEMA)),
                         "adapters without a schema entry: no form can be generated for them")

    def test_no_schema_for_a_tool_that_does_not_exist(self):
        self.assertFalse(sorted(set(schema.SCHEMA) - set(ADAPTERS)))

    def test_every_wired_tool_is_a_tool_or_a_declared_driver(self):
        wired = {t for t, v in REGISTRY.items() if v.get("wired")}
        unexplained = sorted(wired - set(schema.SCHEMA) - set(schema.DRIVERS))
        self.assertFalse(unexplained, "wired, but neither has a schema nor is declared a driver: %s"
                         % unexplained)

    def test_schema_matches_what_adapters_read(self):
        bad = []
        for tool in sorted(ADAPTERS):
            described = set(schema.SCHEMA[tool])
            # A few parameters are read by plain/chain.py instead of by the adapter: they change the
            # input-building prelude, not the tool's command line. They are named in CHAIN_PARAMS,
            # which is the whole point: an undeclared field that no code reads looks identical to a
            # field that silently does nothing.
            read = (READS[tool] | set(chain.CHAIN_PARAMS.get(tool, ()))) - UNREACHABLE.get(tool, set())
            for p in sorted(read - described):
                bad.append("%s: adapter reads %r, schema does not describe it" % (tool, p))
            for p in sorted(described - read):
                bad.append("%s: schema describes %r, no adapter reads it" % (tool, p))
        self.assertFalse(bad, "\n" + "\n".join(bad))

    def test_every_chain_param_is_really_read_by_the_chain(self):
        """The other half of that exception: if chain.py stops reading one, the field goes dead and
        the test above would have been taught to ignore it."""
        src = (ROOT / "plain" / "chain.py").read_text(encoding="utf-8")
        for tool, names in sorted(chain.CHAIN_PARAMS.items()):
            for name in names:
                self.assertIn(name, src, "%s: chain.py no longer reads %r" % (tool, name))
                self.assertIn(name, schema.SCHEMA[tool], "%s: %r is not in its schema" % (tool, name))

    def test_unreachable_list_does_not_rot(self):
        """Every exception must still be a parameter the scan finds, or it is stale."""
        for tool, names in sorted(UNREACHABLE.items()):
            self.assertTrue(names <= READS[tool],
                            "%s: stale UNREACHABLE entries %s" % (tool, sorted(names - READS[tool])))

    def test_registry_documents_every_parameter(self):
        """The prose catalogue is what `launch.py tools` prints, so it must not lag behind either."""
        bad = []
        for tool in sorted(ADAPTERS):
            documented = set(REGISTRY.get(tool, {}).get("params", {}) or {})
            for p in sorted(set(schema.SCHEMA[tool]) - documented):
                bad.append("%s: %r is in the schema but undocumented in registry.params" % (tool, p))
        self.assertFalse(bad, "\n" + "\n".join(bad))


class SchemaShape(unittest.TestCase):
    def test_upload_matches_file_params(self):
        for tool in sorted(ADAPTERS):
            fp = set(getattr(ADAPTERS[tool], "FILE_PARAMS", []))
            marked = {k for k, v in schema.SCHEMA[tool].items() if v.get("upload")}
            self.assertEqual(marked, fp, "%s: upload flags and FILE_PARAMS disagree" % tool)

    def test_file_params_are_file_or_dir(self):
        for tool in sorted(ADAPTERS):
            for p in getattr(ADAPTERS[tool], "FILE_PARAMS", []):
                self.assertIn(schema.SCHEMA[tool][p]["type"], ("file", "dir"),
                              "%s/%s is uploaded, so its type must be file or dir" % (tool, p))

    def test_types_and_tiers_are_known(self):
        types = {"str", "int", "float", "bool", "choice", "range", "csvlist", "file", "dir", "raw"}
        for tool, params in sorted(schema.SCHEMA.items()):
            for name, spec in params.items():
                self.assertIn(spec["type"], types, "%s/%s" % (tool, name))
                self.assertIn(spec["tier"], ("basic", "advanced"), "%s/%s" % (tool, name))
                self.assertTrue(spec["help"].strip(), "%s/%s has no help text" % (tool, name))

    def test_bool_defaults_are_the_strings_adapters_test_for(self):
        for tool, params in sorted(schema.SCHEMA.items()):
            for name, spec in params.items():
                if spec["type"] == "bool" and "default" in spec:
                    self.assertIn(spec["default"], ("true", "false"),
                                  "%s/%s: adapters compare str(value).lower() to 'true'" % (tool, name))

    def test_choice_defaults_are_choices(self):
        for tool, params in sorted(schema.SCHEMA.items()):
            for name, spec in params.items():
                if spec["type"] == "choice" and "default" in spec:
                    self.assertIn(spec["default"], spec["choices"], "%s/%s" % (tool, name))

    def test_catalogue_is_json_serialisable(self):
        blob = json.dumps(schema.catalogue(), sort_keys=True)
        self.assertIn("rfd3", json.loads(blob))

    def test_required_params_are_enforced_by_the_adapter(self):
        """Every tool must refuse an empty parameter set. Proves `required` is not decoration."""
        for tool in sorted(ADAPTERS):
            if not schema.required(tool) and not schema.one_of_groups(tool):
                continue
            with self.assertRaises(SystemExit, msg="%s accepted no parameters at all" % tool):
                _render(tool, {}, None)


class DeclaredDefaults(unittest.TestCase):
    def test_declared_defaults_are_the_adapters_defaults(self):
        bad = []
        for tool, cases in sorted(CASES.items()):
            for case, (params, ov) in sorted(cases.items()):
                base = _render(tool, params, ov)
                for name, value in sorted(schema.defaults(tool).items()):
                    spec = schema.SCHEMA[tool][name]
                    if name in params or spec.get("conditional"):
                        continue
                    with_default = _render(tool, dict(params, **{name: value}), ov)
                    if with_default != base:
                        bad.append("%s/%s: setting %s=%r is not the same as leaving it out, so the "
                                   "schema default is not the adapter's" % (tool, case, name, value))
        self.assertFalse(bad, "\n" + "\n".join(bad))


if __name__ == "__main__":
    unittest.main()

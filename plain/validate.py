"""Check a parameter set against the schema, before anything is rendered or sent.

This runs on the server, not only in the browser. A page can be stale, a field can be disabled, a
request can arrive from `curl`: client-side validation is a convenience and never a guarantee.

It returns problems rather than raising, so a form can show all of them at once instead of one per
round trip. Two severities:

  error    the run must not be built. Missing required parameter, unknown parameter, wrong type,
           a value outside the tool's bounds, or two parameters that exclude each other.
  warning  the run is buildable but something deserves a second look, mostly shell metacharacters
           in the free-form parameters.

Why `unknown` is an error and not a warning: `-p num_design=20` (singular) is accepted by the CLI
today, lands in a dict nobody reads, and the job runs with the default 10. Nothing fails, and the
mistake is only visible in the rendered script. The schema makes that detectable, so it is caught.
"""
import re

from plain import schema

_INT = re.compile(r"^[+-]?\d+$")
_FLOAT = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
_RANGE = re.compile(r"^(\d+)-(\d+)$")
# Characters that start a command substitution or chain another command. `$` alone is deliberately
# allowed: the CPU utilities are documented to use $IN and $OUT, and the job defines them.
_SHELLY = re.compile(r"`|\$\(|;|&&|\|\||>>|(?<![\w$])\|(?![\w|])")


def _problem(param, code, message, severity="error"):
    return dict(param=param, code=code, message=message, severity=severity)


def _check_value(tool, name, spec, raw, out):
    value = str(raw)
    kind = spec["type"]
    if value == "":
        if spec.get("required"):
            out.append(_problem(name, "empty", "%s is required and cannot be empty" % name))
        return

    if kind == "int":
        if not _INT.match(value):
            out.append(_problem(name, "not_an_int", "%s must be a whole number, got %r" % (name, value)))
            return
        number = int(value)
    elif kind == "float":
        if not _FLOAT.match(value):
            out.append(_problem(name, "not_a_number", "%s must be a number, got %r" % (name, value)))
            return
        number = float(value)
    else:
        number = None

    if number is not None:
        if spec.get("min") is not None and number < spec["min"]:
            out.append(_problem(name, "too_small", "%s must be at least %s" % (name, spec["min"])))
        if spec.get("max") is not None and number > spec["max"]:
            out.append(_problem(name, "too_large", "%s must be at most %s" % (name, spec["max"])))

    if kind == "bool" and value.lower() not in ("true", "false"):
        out.append(_problem(name, "not_a_bool", "%s must be true or false, got %r. Anything else is "
                                                "read as false, silently" % (name, value)))

    if kind == "choice" and value not in spec.get("choices", ()):
        out.append(_problem(name, "not_a_choice", "%s must be one of %s, got %r"
                            % (name, ", ".join(spec["choices"]), value)))

    if kind == "range":
        m = _RANGE.match(value)
        if not m:
            out.append(_problem(name, "not_a_range", "%s must be two numbers as lo-hi, e.g. 50-120, "
                                                     "got %r" % (name, value)))
        elif int(m.group(1)) > int(m.group(2)):
            out.append(_problem(name, "range_inverted", "%s has its lower bound above its upper bound"
                                % name))

    if kind == "csvlist":
        items = value.split(",")
        if any(i.strip() != i or i == "" for i in items):
            out.append(_problem(name, "bad_list", "%s is a comma-separated list with no spaces and no "
                                                  "empty entries" % name))

    if "\n" in value or "\r" in value:
        out.append(_problem(name, "newline", "%s contains a line break, which would break the job "
                                             "script apart" % name))
    elif kind == "raw" and _SHELLY.search(value):
        out.append(_problem(name, "shell_metacharacters",
                            "%s is passed to the command line as written, without quoting, and it "
                            "contains shell metacharacters. Read the rendered script before sending it"
                            % name, severity="warning"))


def validate(tool, params):
    """Return a list of problems for this parameter set. An empty list means it is acceptable."""
    if tool in schema.DRIVERS:
        return [_problem(None, "driver", "%s is a driver, not a job: run it with `launch.py optimize`"
                         % tool)]
    if tool not in schema.SCHEMA:
        return [_problem(None, "unknown_tool", "no such tool: %s" % tool)]
    fields, out = schema.SCHEMA[tool], []

    for name in sorted(params):
        if name not in fields:
            near = [k for k in fields if k.startswith(name[:4])]
            hint = ". Did you mean %s?" % " or ".join(sorted(near)) if near else ""
            out.append(_problem(name, "unknown", "%s takes no parameter called %r%s. It would be "
                                                 "ignored without any error" % (tool, name, hint)))

    given = {k: v for k, v in params.items() if k in fields and str(v) != ""}

    for name, spec in fields.items():
        if spec.get("required") and name not in given:
            out.append(_problem(name, "missing", "%s is required" % name))

    for group, members in sorted(schema.one_of_groups(tool).items()):
        present = sorted(m for m in members if m in given)
        if not present:
            out.append(_problem(None, "need_one_of", "give one of %s" % " or ".join(sorted(members))))
        elif len(present) > 1:
            out.append(_problem(present[1], "too_many_of",
                                "%s and %s exclude each other; give only one, because the adapter "
                                "silently uses one and ignores the other"
                                % (present[0], " and ".join(present[1:]))))

    for name, value in sorted(given.items()):
        _check_value(tool, name, fields[name], value, out)

    return out


def errors(problems):
    return [p for p in problems if p["severity"] == "error"]


def warnings(problems):
    return [p for p in problems if p["severity"] == "warning"]

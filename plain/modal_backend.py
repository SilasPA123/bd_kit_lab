"""Modal backend: render a tool step into a bash script and run it on a deployed Modal app.

The tool commands are NOT re-implemented here. `render_script` calls the same adapters the SLURM
backend uses, handing them modal_profile.json (image paths instead of cluster paths), so a step runs
the identical command line on both backends. Rendering is pure and stdlib only; `modal` is imported
lazily, and only by the functions that really talk to Modal.

Volume I/O goes through the `modal volume` CLI, and only spawn/status use the SDK. The deployed app
(`modal deploy modal_app.py`) is what lets a job outlive the local process.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

from .adapters import ADAPTERS
from .core import ROOT

SUPPORTED = ("rfd3", "rfd4", "rfd4_search", "rfd4_evaluate", "mpnn", "esmfold2", "bindcraft2", "boltzgen", "mosaic")
FUNCTIONS = {"rfd3": "rfd3_step", "rfd4": "rfd4_step", "rfd4_search": "rfd4_step", "rfd4_evaluate": "rfd4_step",
             "mpnn": "mpnn_step", "esmfold2": "esmfold2_step", "bindcraft2": "bindcraft2_step",
             "boltzgen": "boltzgen_step", "mosaic": "mosaic_step"}
STATE = ROOT / ".last_run_modal.json"


def load_profile(path=None):
    return json.loads(Path(path or ROOT / "modal_profile.json").read_text())


def check_tool(tool):
    if tool not in SUPPORTED:
        raise SystemExit("[modal] '%s' is not wired for Modal yet. Supported: %s"
                         % (tool, ", ".join(SUPPORTED)))


def _bc2_config(cfg_path, run_id, mprof):
    """A BC2 campaign JSON written for the cluster -> (rewritten copy, uploads).

    Each target_path (a cluster path) is resolved to a local file with the same name next to the config,
    uploaded, and repointed to the runs volume; project_folder moves under the run's out/ so modal-get
    fetches the designs. The original JSON is never touched.
    """
    import tempfile
    cfg_path = Path(cfg_path)
    cfg = json.loads(cfg_path.read_text())
    base, uploads = mprof["runs"]["base_dir"], []
    for tg in cfg.get("targets", []):
        local = cfg_path.parent / Path(tg["target_path"]).name
        if not local.exists():
            raise SystemExit("[modal] target %s for %s not found next to the config (%s)" % (tg["target_path"], tg.get("name"), local))
        rel = "%s/inputs/%s" % (run_id, local.name)
        uploads.append((local, rel))
        tg["target_path"] = "%s/%s" % (base, rel)
    cfg["project_folder"] = "%s/%s/out/bc2" % (base, run_id)
    tmp = Path(tempfile.mkdtemp(prefix="bc2cfg_")) / cfg_path.name
    tmp.write_text(json.dumps(cfg, indent=2))
    rel = "%s/inputs/%s" % (run_id, cfg_path.name)
    uploads.append((tmp, rel))
    return "%s/%s" % (base, rel), uploads


def prepare_params(tool, params, run_id, mprof):
    """Return (params with local files rewritten to volume paths, [(local, volume_relative_path)])."""
    uploads, new = [], dict(params)
    if tool == "bindcraft2" and params.get("config") and Path(params["config"]).exists():
        new["config"], uploads = _bc2_config(params["config"], run_id, mprof)
        return new, uploads
    for k in getattr(ADAPTERS[tool], "FILE_PARAMS", []):
        v = params.get(k)
        if v and Path(v).exists():
            local = Path(v)
            rel = "%s/inputs/%s" % (run_id, local.name)
            uploads.append((local, rel))
            new[k] = "%s/%s" % (mprof["runs"]["base_dir"], rel)
    return new, uploads


def render_script(tool, params, run_id, mprof):
    """Pure: the bash text one Modal step executes. `params` must already be rewritten."""
    check_tool(tool)
    base = mprof["runs"]["base_dir"]
    run_dir = "%s/%s" % (base, run_id)
    out = run_dir + "/out"
    body = ADAPTERS[tool](params, mprof["tools"][tool], out, mprof)
    return "\n".join([
        "#!/bin/bash",
        "set -u",
        "FAIL=0",
        "export PLAIN_REPO=%s" % mprof["ssh"]["remote_repo_dir"],
        "export SCRATCH=%s/%s" % (mprof["runs"]["scratch_dir"], run_id),
        'mkdir -p "$SCRATCH" %s %s/inputs' % (out, run_dir),
        'cd %s' % run_dir,
        'echo "== plain step (modal): %s  $(date)"' % tool,
        "",
        body.rstrip(),
        "",
        'rc=$?; [ "$FAIL" -ne 0 ] && rc=1',
        'echo "== finished rc=$rc  $(date)"',
        "exit $rc",
        "",
    ])


CA_PATCH = ROOT / "ca_patch"  # makes certifi trust the campus TLS-inspection CA (see ca_patch/sitecustomize.py)


def _ca_env():
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(CA_PATCH)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    return env


def _apply_ca():
    """In-process equivalent of _ca_env(); must run before `import modal` creates a channel."""
    if CA_PATCH.is_dir() and str(CA_PATCH) not in sys.path:
        sys.path.insert(0, str(CA_PATCH))
        import sitecustomize  # noqa: F401  (patches certifi.where on import)


def _cli(*args):
    r = subprocess.run([sys.executable, "-m", "modal"] + list(args), capture_output=True, text=True,
                       env=_ca_env())
    return r


def upload(mprof, uploads):
    vol = mprof["modal"]["runs_volume"]
    for local, rel in uploads:
        r = _cli("volume", "put", "--force", vol, str(local), "/" + rel)
        if r.returncode:
            raise SystemExit("[modal] upload of %s failed: %s" % (local, (r.stderr or r.stdout).strip()))


def spawn(tool, script, run_id, mprof):
    """Start the step detached on the deployed app. Returns the FunctionCall id."""
    _apply_ca()
    import modal
    fn = modal.Function.from_name(mprof["modal"]["app_name"], FUNCTIONS[tool])
    call = fn.spawn(run_id, script)
    STATE.write_text(json.dumps({"run_id": run_id, "tool": tool, "call_id": call.object_id}))
    return call.object_id


def last():
    if not STATE.exists():
        raise SystemExit("no previous modal run recorded")
    return json.loads(STATE.read_text())


def status(call_id):
    _apply_ca()
    import modal
    call = modal.FunctionCall.from_id(call_id)
    try:
        rc = call.get(timeout=0)
    except TimeoutError:
        return "RUNNING"
    return "DONE rc=%s" % rc


def fetch(mprof, run_id, dest):
    r = _cli("volume", "get", "--force", mprof["modal"]["runs_volume"], "/%s/out" % run_id, str(dest))
    return (r.stdout + r.stderr).strip()

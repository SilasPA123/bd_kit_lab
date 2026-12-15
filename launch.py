#!/usr/bin/env python3
"""pipeline_plain: modular protein-design toolbox for the Duke DCC cluster.

    python launch.py tools [--category backbone]
    python launch.py recommend binder
    python launch.py doctor                       # read-only ssh: does every profile path exist?
    python launch.py run rfd1 -p pdb=t.pdb -p contigs="[A1-100/0 60-80]"          # DRY RUN: prints sbatch
    python launch.py run rfd1 -p pdb=t.pdb -p contigs=... --submit                 # really submits
    python launch.py make-inputs --fasta seqs/x.fa --out af3_in --design-chains B \
        --target-fasta target.fa --target-chains A
    python launch.py push                         # copy scripts/ to the cluster (needed for esmfold2)
    python launch.py status | logs
    python launch.py runs                         # every job of yours lately (read-only)
    python launch.py download <run_id>            # list a run's outputs; --path/--kind/--all to fetch
    python launch.py cancel <job_id> --yes        # scancel one of your jobs
    python launch.py run mpnn -p pdb=x.pdb -p chains=A --backend modal            # DRY RUN on Modal
    python launch.py modal-status | modal-get [--dest DIR]                        # Modal run state / outputs

`run` never touches the cluster unless --submit is given.
"""
import argparse
import json
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plain import core, inputs, recommend, verbs  # noqa: E402
from plain import modal_backend  # noqa: E402  (stdlib only; `modal` itself is imported lazily)
from plain.registry import LOCAL_BIN, REGISTRY  # noqa: E402

STATE = core.ROOT / ".last_run.json"


def cmd_tools(a, prof):
    for name, t in sorted(REGISTRY.items(), key=lambda kv: (kv[1]["category"], kv[0])):
        if a.category and t["category"] != a.category:
            continue
        state = "wired" if t["wired"] else ("BLOCKED" if t.get("blocked") else "-")
        print("%-11s %-10s %-9s %s" % (name, t["category"], state, t["summary"]))
        if t.get("blocked"):
            print("      why blocked: %s" % t["blocked"])
        if a.verbose:
            if t.get("notes"):
                print("      note: %s" % t["notes"])
            for k, v in (t["params"] or {}).items():
                print("      %-22s %s" % (k, v))


def cmd_recommend(a, prof):
    print(recommend.describe(a.problem))


def cmd_setup_bin(a, prof):
    """Copy the shared CPU binaries into your own space and make them executable.

    The originals (mmseqs, cd-hit, cd-hit-est, seqkit) are mode -rw-r--r-- and owned by another
    user, so they cannot be executed where they live and I must not chmod someone else's files.
    """
    dest = prof["runs"]["local_bin_dir"]
    srcs = []
    for tool in sorted(LOCAL_BIN):
        blk = prof["tools"][tool]
        for key in ("source_bin", "source_bin_extra"):
            if blk.get(key):
                srcs.append(blk[key])
    print("This WRITES to the cluster. It will:")
    print("  mkdir -p %s" % dest)
    for s in srcs:
        print("  cp %s  ->  %s/%s   (then chmod +x)" % (s, dest, Path(s).name))
    print("\nIt copies about 30 MB into your own group space and touches nothing owned by others.")
    if not a.yes:
        print("\nRe-run with --yes to actually do it.")
        return
    cmd = "mkdir -p %s && " % dest + " && ".join(
        "cp -n %s %s/ " % (s, dest) for s in srcs) + " ; chmod u+x %s/* && ls -l %s" % (dest, dest)
    r = core.ssh(prof, cmd)
    print(r.stdout.strip() or r.stderr.strip())


def cmd_doctor(a, prof):
    checks = []
    for tool, block in prof["tools"].items():
        for k, v in block.items():
            if isinstance(v, str) and v.startswith("/"):
                checks.append((tool, k, v))
    for tool, exe in sorted(LOCAL_BIN.items()):
        checks.append((tool, "plain_bin/" + exe, "%s/%s" % (prof["runs"]["local_bin_dir"], exe)))
    script = "; ".join('[ -e %s ] && echo "OK|%s|%s" || echo "MISSING|%s|%s"' % (
        shlex.quote(v), t, k, t, k) for t, k, v in checks)
    r = core.ssh(prof, script)
    if r.returncode != 0 and not r.stdout:
        sys.exit("ssh failed: " + r.stderr.strip())
    bad, answered = 0, []
    for line in r.stdout.splitlines():
        f = line.split("|")
        if len(f) != 3 or f[0] not in ("OK", "MISSING"):
            continue                    # whatever the login shell printed of its own, or a cut line
        answered.append((f[1], f[2]))
        bad += f[0] != "OK"
        print("%-8s %-12s %s" % (f[0], f[1], f[2]))
    # Count the ANSWERS, do not just total the failures. On 2026-12-08 this printed
    # "0 path(s) missing" having heard back about 62 of the 82 checks it built: ssh silently
    # truncated the 10 775-byte command, returncode 0 and stderr empty (core.ssh now pipes a long
    # one to `bash -s`, so it cannot happen here again, but a check that only counts the bad
    # answers cannot tell "nothing failed" from "nothing ran", whatever the cause).
    if len(answered) != len(checks):
        never = sorted(set((t, k) for t, k, _ in checks) - set(answered))
        print("\n%d of %d checks answered. These were never looked at:" % (len(answered), len(checks)))
        for t, k in never:
            print("%-8s %-12s %s" % ("?", t, k))
        sys.exit("doctor could not check %d path(s), so the result above is NOT a clean bill of health"
                 % len(never))
    print("\n%d of %d path(s) missing" % (bad, len(checks)))


def _params(a):
    params = {}
    for kv in a.param or []:
        if "=" not in kv:
            sys.exit("--param needs key=value, got: " + kv)
        k, v = kv.split("=", 1)
        params[k] = v
    return params


#: The sbatch fields a run can override from the command line, flag -> sbatch key. `cpus` is
#: spelled shorter than the field it sets, and it is NOT `--cpu`: that one is a switch that moves
#: the whole job to the cpu_slurm block and drops the GPU, which is a different decision.
SLURM_FLAGS = dict(partition="partition", gres="gres", mem="mem", time="time",
                   cpus="cpus_per_task")


def _slurm(a):
    sl = {}
    for flag, key in SLURM_FLAGS.items():
        if getattr(a, flag, None):
            sl[key] = getattr(a, flag)
    if getattr(a, "cpu", False):
        sl["_force_cpu"] = True       # use the cpu_slurm block and drop --gres entirely
    return sl


def cmd_plan(a, prof):
    """Preflight: the script plus the checks that need the cluster. Reads, never writes.

    The same answer `POST /api/runs/plan` gives the GUI, so a problem found in one front end reads
    the same in the other. Everything it runs on the cluster is stat, ls, df, squeue and sinfo, sent
    through ReadOnlyTransport, which refuses anything else.
    """
    from plain import api
    from plain import plan as planning
    from plain.transport import ReadOnlyTransport, SshTransport
    t = ReadOnlyTransport(SshTransport(prof))
    health = runs = None
    if not a.quick:
        try:
            health = api.health(prof, t)
            runs = api.list_runs(prof, t, days=14, limit=100000)
        except api.ApiError as exc:
            print("# could not read access or history (%s); those checks will say unknown" % exc.code)
    p = planning.plan(a.tool, _params(a), prof, t, overrides=_slurm(a), label=a.label,
                      health=health, runs=runs)
    if a.json:
        print(json.dumps(p, indent=1, sort_keys=True))
        return
    print("# PLAN. Nothing created, uploaded or submitted.")
    print("# run dir: %s" % p["run_dir"])
    for c in p["checks"]:
        print("%-8s %-22s %s" % (c["status"].upper(), c["label"], c["message"]))
        if c["hint"] and c["status"] != "pass":
            print("%-8s %-22s %s" % ("", "", c["hint"]))
    e, h = p["estimate"], p["estimate"]["history"]
    print("\n# reserving %s, %s GPU-hours; history: %s"
          % (p["slurm"].get("time"), e["gpu_hours"],
             "%s past runs, median %s h" % (h["n"], h["median_hours"]) if h["n"] else "none for this tool"))
    print("# plan token %s\n" % p["plan_token"][:16])
    print(p["script"])
    if not p["ok"]:
        sys.exit("\nA check failed. Fix it before submitting.")


def cmd_run(a, prof):
    params = _params(a)
    if a.backend == "modal":
        return cmd_run_modal(a, params)
    if REGISTRY.get(a.tool, {}).get("driver"):
        sys.exit("'%s' is a driver, not a single sbatch job: it submits other tools' jobs in rounds. Use\n"
                 "  python launch.py optimize init --config <json> --dir runs/<name>\n"
                 "  python launch.py optimize step --dir runs/<name>        (dry run)\n"
                 "  python launch.py optimize run  --dir runs/<name> --submit\n"
                 "and read optimization/README.md. First live use: one round on one binder." % a.tool)
    if a.tool not in core.ADAPTERS:
        sys.exit("'%s' is registered but has no adapter yet. Wired tools: %s"
                 % (a.tool, ", ".join(sorted(core.ADAPTERS))))
    run_id = core.new_run_id(a.tool, a.label)
    run_dir = "%s/%s" % (prof["runs"]["base_dir"], run_id)
    params = core.prepare_files(a.tool, params, prof, run_dir, upload=False)
    script = core.render_sbatch(a.tool, params, prof, run_dir, _slurm(a))
    if not a.submit:
        print("# DRY RUN. Nothing sent to the cluster. Run dir would be: %s\n" % run_dir)
        print(script)
        return
    rq = shlex.quote(run_dir)
    r = core.ssh(prof, "mkdir -p %s" % shlex.quote(run_dir + "/inputs"))
    if r.returncode:
        sys.exit("mkdir failed: " + r.stderr)
    core.prepare_files(a.tool, {k: v for k, v in (kv.split("=", 1) for kv in a.param or [])},
                       prof, run_dir, upload=True)
    r = core.ssh(prof, "cat > %s/job.sbatch && cd %s && sbatch job.sbatch" % (rq, rq), stdin=script)
    print(r.stdout.strip() or r.stderr.strip())
    if r.returncode == 0:
        STATE.write_text(json.dumps({"run_dir": run_dir, "tool": a.tool, "sbatch": r.stdout.strip()}))


def cmd_run_modal(a, params):
    """Same params and same adapters as SLURM; only the profile and the transport differ."""
    mprof = modal_backend.load_profile()
    modal_backend.check_tool(a.tool)
    run_id = core.new_run_id(a.tool, a.label)
    params, uploads = modal_backend.prepare_params(a.tool, params, run_id, mprof)
    script = modal_backend.render_script(a.tool, params, run_id, mprof)
    if not a.submit:
        print("# DRY RUN. Nothing sent to Modal (no upload, no spawn, no cost). Run id: %s" % run_id)
        for local, rel in uploads:
            print("# would upload %s -> volume %s:/%s" % (local, mprof["modal"]["runs_volume"], rel))
        print("# gpu: %s\n" % mprof["modal"]["gpu"].get(a.tool))
        print(script)
        return
    modal_backend.upload(mprof, uploads)
    call_id = modal_backend.spawn(a.tool, script, run_id, mprof)
    print("spawned %s on Modal. run_id=%s call_id=%s" % (a.tool, run_id, call_id))
    print("check: python launch.py modal-status   |   fetch: python launch.py modal-get")


def cmd_modal_status(a, prof):
    s = modal_backend.last()
    print("%s  %s  %s" % (s["run_id"], s["tool"], modal_backend.status(s["call_id"])))


def cmd_modal_get(a, prof):
    s = modal_backend.last()
    dest = Path(a.dest) if a.dest else core.ROOT / "outputs" / s["run_id"]
    dest.mkdir(parents=True, exist_ok=True)
    print(modal_backend.fetch(modal_backend.load_profile(), s["run_id"], dest) or "downloaded to %s" % dest)


def cmd_make_inputs(a, prof):
    dc = a.design_chains.split(",")
    tc = a.target_chains.split(",") if a.target_chains else None
    files = inputs.from_mpnn_fasta(a.fasta, a.out, dc, a.target_fasta, tc, empty_msa_all=a.empty_msa_all)
    print("wrote %d JSON(s) under %s" % (len(files), a.out))


def cmd_push(a, prof):
    dest = prof["ssh"]["remote_repo_dir"]
    print("Will create %s and copy scripts/ into it (write inside my own kit dir only)." % dest)
    core.ssh(prof, "mkdir -p %s" % dest)
    r = core.scp_up(prof, core.ROOT / "scripts", dest, recursive=True)
    if r.returncode == 0:
        # plain/inputs.py builds the AF3 JSON, here and in `make-inputs`. A chained run needs it ON
        # the cluster, between two jobs, so it goes next to the scripts as `_inputs.py`, which is
        # what `scripts/make_af3_inputs.py` imports there. Copied rather than duplicated: two copies
        # of the empty-MSA rule would eventually disagree, and only one of them would be running.
        r = core.scp_up(prof, core.ROOT / "plain" / "inputs.py", dest + "/scripts/_inputs.py")
    print(r.stderr.strip() or "pushed")


def _last(prof):
    if not STATE.exists():
        sys.exit("no previous run recorded")
    return json.loads(STATE.read_text())


def cmd_status(a, prof):
    print(core.ssh(prof, "squeue -u %s -o '%%i %%j %%T %%M'" % prof["ssh"]["user"]).stdout)


def cmd_logs(a, prof):
    s = _last(prof)
    print(core.ssh(prof, "tail -n %d $(ls -t %s/slurm_*.log | head -1)" % (a.lines, s["run_dir"])).stdout)


def cmd_optimize(a, prof):
    """Successive interface-redesign rounds on a selected binder (see optimization/README.md). Dry run unless --submit is given."""
    from optimization import cli
    sys.exit(cli.main(a.rest))


def build_parser():
    """The whole CLI surface, as a value. main() dispatches it; a test can read it."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("tools"); p.add_argument("--category"); p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_tools)
    p = sub.add_parser("recommend"); p.add_argument("problem", choices=sorted(recommend.PROBLEMS))
    p.set_defaults(fn=cmd_recommend)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    p = sub.add_parser("run"); p.add_argument("tool", choices=sorted(REGISTRY))
    p.add_argument("-p", "--param", action="append"); p.add_argument("--label")
    p.add_argument("--submit", action="store_true", help="actually upload + sbatch/spawn (default: dry run)")
    p.add_argument("--backend", choices=["slurm", "modal"], default="slurm")
    p.add_argument("--cpu", action="store_true", help="force the cpu_slurm block and request no GPU")
    for k in SLURM_FLAGS:
        p.add_argument("--" + k, help="override this sbatch field (--cpus sets cpus-per-task)")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("plan", help="preflight a run: the script plus the checks that need the cluster "
                                    "(read-only, creates nothing)")
    p.add_argument("tool", choices=sorted(REGISTRY))
    p.add_argument("-p", "--param", action="append"); p.add_argument("--label")
    p.add_argument("--cpu", action="store_true", help="force the cpu_slurm block and request no GPU")
    p.add_argument("--quick", action="store_true", help="skip the access and history lookups (one ssh call)")
    p.add_argument("--json", action="store_true")
    for k in SLURM_FLAGS:
        p.add_argument("--" + k, help="override this sbatch field (--cpus sets cpus-per-task)")
    p.set_defaults(fn=cmd_plan)
    p = sub.add_parser("make-inputs"); p.add_argument("--fasta", required=True); p.add_argument("--out", required=True)
    p.add_argument("--design-chains", required=True); p.add_argument("--target-fasta")
    p.add_argument("--target-chains"); p.add_argument("--empty-msa-all", action="store_true")
    p.set_defaults(fn=cmd_make_inputs)
    p = sub.add_parser("setup-bin", help="copy shared CPU binaries into your own plain_bin/ and chmod them")
    p.add_argument("--yes", action="store_true"); p.set_defaults(fn=cmd_setup_bin)
    verbs.add_to(sub)          # runs | download | cancel | package, from bd_core, one line
    sub.add_parser("push").set_defaults(fn=cmd_push)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    sub.add_parser("modal-status").set_defaults(fn=cmd_modal_status)
    p = sub.add_parser("modal-get"); p.add_argument("--dest"); p.set_defaults(fn=cmd_modal_get)
    p = sub.add_parser("logs"); p.add_argument("--lines", type=int, default=60); p.set_defaults(fn=cmd_logs)
    p = sub.add_parser("optimize", help="optimization module: rounds of SolubleMPNN interface redesign + AF3/ESMFold2 re-prediction")
    p.add_argument("rest", nargs=argparse.REMAINDER, help="init|step|run|status|extend|retry|best|report ... (python -m optimization --help)")
    p.set_defaults(fn=cmd_optimize)
    return ap


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "optimize":      # pass everything after `optimize` straight to the module (argparse REMAINDER drops leading options)
        from optimization import cli
        sys.exit(cli.main(sys.argv[2:]))
    a = build_parser().parse_args()
    a.fn(a, core.load_profile(a.profile))


if __name__ == "__main__":
    main()

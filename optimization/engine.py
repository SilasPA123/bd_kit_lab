"""The optimization engine: successive rounds of interface redesign -> re-prediction -> scoring -> decision. Standard library only.

One round:  parents (best designs so far) -> ProteinMPNN on the interface (several sampling 'arms') -> sequence filters + de-duplication
            -> [optional cheap screen] -> final prediction against EVERY target -> score -> objective -> monitor -> next parents.
Round 0 re-predicts the given binder with the same predictor, so every later number is comparable to a real baseline.

The engine never talks to a cluster: it calls a Backend (backends/base.py). Its state lives in <workdir>/state.json and is written after
every transition, so `step()` can be called once now and again next week; `extend()` raises the round budget; nothing is ever lost
because parents are always drawn from the GLOBAL ranking, not from the previous round only.
"""
import csv
import json
import os
import shutil
import time

from . import config as C
from . import inputs as I
from . import monitor as M
from . import objective as O
from . import sampler as P
from . import state as S
from . import structure as ST
from .backends.base import COMPLETED, FAILED


class EngineError(RuntimeError):
    pass


class Engine:
    def __init__(self, workdir, backend, log=print):
        self.dir = workdir
        self.be = backend
        self.log = log
        self._dry = False

    # ------------------------------------------------------------------ lifecycle
    @classmethod
    def init(cls, workdir, user_cfg, backend, log=print):
        cfg = C.build(user_cfg)
        os.makedirs(os.path.join(workdir, "given"), exist_ok=True)
        ext = os.path.splitext(cfg["binder"]["structure"])[1] or ".pdb"
        given = os.path.join(workdir, "given", "binder_complex" + ext)
        shutil.copyfile(cfg["binder"]["structure"], given)
        cfg["binder"]["structure"] = given
        seq = cfg["binder"]["sequence"].strip().upper()
        st = {"version": 1, "config": cfg, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "round": -1, "rounds_target": cfg["rounds"],
              "phase": "idle", "cur": None, "designs": {"p0": {"id": "p0", "seq": seq, "parent": None, "round": 0, "arm": None}},
              "history": [], "assess": {}, "seen": [seq], "n_predictions": 0, "stop_reason": None, "error": None}
        S.save(workdir, st)
        e = cls(workdir, backend, log)
        e.st = st
        e._check_given()
        return e

    @classmethod
    def load(cls, workdir, backend, log=print):
        e = cls(workdir, backend, log)
        e.st = S.load(workdir)
        return e

    def _check_given(self):
        cfg = self.st["config"]
        s = ST.read_structure(cfg["binder"]["structure"])
        ch = cfg["binder"]["chain"]
        if ch not in s.chains:
            raise EngineError("binder chain %s not in %s (chains: %s)" % (ch, cfg["binder"]["structure"], list(s.chains)))
        if s.sequence(ch) != self.st["designs"]["p0"]["seq"]:
            raise EngineError("binder.sequence does not match chain %s of the structure (%d vs %d residues)" %
                              (ch, len(s.sequence(ch)), len(self.st["designs"]["p0"]["seq"])))

    # ------------------------------------------------------------------ public controls
    def extend(self, rounds):
        """Raise the round budget by `rounds` and reopen a campaign that stopped because the budget was used."""
        self.st["rounds_target"] += rounds
        if self.st["stop_reason"] and ("budget" in self.st["stop_reason"] or "plateau" in self.st["stop_reason"] or "target" in self.st["stop_reason"]):
            self.st["stop_reason"] = None
        S.save(self.dir, self.st)

    def retry(self):
        """Resubmit the stage that failed (design -> restart the round, predict -> resubmit chunks, score -> resubmit)."""
        back = {"design_wait": "idle", "pred_wait": "pred_submit", "score_wait": "score_submit"}
        ph = self.st["phase"]
        if ph in back:
            if ph == "design_wait":
                self.st["cur"] = None
            self.st["phase"] = back[ph]
        self.st["error"] = None
        S.save(self.dir, self.st)

    def set_monitor(self, **kw):
        self.st["config"]["monitor"].update(kw)
        S.save(self.dir, self.st)

    # ------------------------------------------------------------------ stepping
    def step(self, max_transitions=12, force_unlock=False):
        """Advance as far as possible without waiting. Returns a list of messages. A dry-run backend leaves the state untouched."""
        out = []
        with S.Lock(self.dir, force_unlock):
            self.st = S.load(self.dir)
            self._dry = False
            for _ in range(max_transitions):
                try:
                    progressed, msg = self._advance()
                except EngineError as e:
                    self.st["error"] = str(e)
                    out.append("BLOCKED: %s" % e)
                    break
                out.append(msg)
                if self._dry or not progressed:
                    break
            if not self._dry:
                S.save(self.dir, self.st)
        for m in out:
            self.log(m)
        return out

    def run(self, poll=60, max_minutes=None, sleep=time.sleep):
        """Keep stepping until the campaign stops, is blocked, or max_minutes passes (intermittent use: just call again later)."""
        t0 = time.time()
        while True:
            msgs = self.step()
            if self._dry or self.st.get("error") or (self.st["phase"] == "idle" and self.st["stop_reason"]):
                return self.st
            if max_minutes and (time.time() - t0) / 60 > max_minutes:
                self.log("max_minutes reached; state saved, call run/step again later")
                return self.st
            if not msgs or msgs[-1].startswith("waiting"):
                sleep(poll)

    # ------------------------------------------------------------------ transitions
    def _advance(self):
        st = self.st
        if st.get("error") and st["phase"] != "idle":
            return False, "BLOCKED: %s (fix the cause, then `retry`)" % st["error"]
        st["error"] = None
        ph = st["phase"]
        if ph == "idle":
            if st["stop_reason"]:
                return False, "finished: %s" % st["stop_reason"]
            nxt = st["round"] + 1
            return (self._begin_baseline() if nxt == 0 else self._begin_round(nxt))
        return {"design_wait": self._design_wait, "pred_submit": self._pred_submit, "pred_wait": self._pred_wait,
                "score_submit": self._score_submit, "score_wait": self._score_wait}[ph]()

    def _dry_check(self, ticket):
        if ticket.get("dry"):
            self._dry = True
            self.log("DRY RUN: would submit %s" % ticket.get("desc"))
        return ticket

    def _begin_baseline(self):
        cfg = self.st["config"]
        final = cfg["predictor"]
        self.st["cur"] = {"round": 0, "pass": "final", "predictor": final, "cand_ids": ["p0"], "design_jobs": []}
        self.st["phase"] = "pred_submit"
        return True, "round 0: baseline prediction of the given binder with %s" % final

    # ---------------- design
    def _parent_structure(self, parent_id, k):
        cfg, st = self.st["config"], self.st
        d = st["designs"][parent_id]
        given = cfg["binder"]["structure"]
        if parent_id == "p0" and cfg["design"]["use_given_structure_for_parent0"]:
            return given
        lim = d.get("limiting") or cfg["targets"][0]["name"]
        dest = os.path.join(self.dir, "models", "%s_%s" % (parent_id, lim))      # no extension: the backend picks .cif or .pdb
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        got = None
        if d.get("pred_ticket"):
            try:
                got = self.be.fetch_model(d["pred_ticket"], parent_id, lim, dest)
            except Exception as e:                                           # a missing model must not kill the round
                self.log("could not fetch model of %s/%s: %r" % (parent_id, lim, e))
        if got:
            return got
        if parent_id == "p0":
            return given
        raise EngineError("no structure available for parent %s (model fetch failed and only p0 has a given structure)" % parent_id)

    def _begin_round(self, k):
        cfg, st = self.st["config"], self.st
        D = cfg["design"]
        parents = P.choose_parents(st["designs"], D["parents"], D["parent_min_hamming"])
        if not parents:
            raise EngineError("no scored design to use as a parent (did the baseline prediction fail?)")
        scopes = list(D["scopes"])
        a = st.get("assess") or {}
        if a.get("status") in ("plateau", "declining") and "shell" not in scopes:
            scopes.append("shell")
            self.log("round %d: progress stalled (%s) -> adding the second shell as an extra arm" % (k, a["status"]))
        arms = ["t%s_%s" % (t, s) for s in scopes for t in D["temps"]]
        table = M.arm_table(st["designs"])
        alloc = M.allocate(arms, table, D["num_seqs"], D["arm_floor"])
        rdir = os.path.join(self.dir, "r%d" % k)
        os.makedirs(rdir, exist_ok=True)
        jobs = []
        for p in parents:
            sp = self._parent_structure(p["id"], k)
            struct = ST.read_structure(sp)
            ch = cfg["binder"]["chain"]
            if ch not in struct.chains or struct.sequence(ch) != p["seq"]:
                raise EngineError("structure for parent %s does not carry its sequence on chain %s" % (p["id"], ch))
            tchains = [c for c in struct.chains if c != ch]
            hold = set(D.get("hold") or [])
            faces = {"interface": ST.facing_positions(struct, ch, tchains, D["interface_cutoff"]),
                     "shell": ST.facing_positions(struct, ch, tchains, D["shell_cutoff"])}
            for scope in scopes:
                mut = [i for i in faces[scope] if i not in hold]
                if not mut:
                    raise EngineError("parent %s has no %s residues within %.1f A of the target; check binder.structure" %
                                      (p["id"], scope, D["interface_cutoff"] if scope == "interface" else D["shell_cutoff"]))
                stem = "%s_%s" % (p["id"], scope)
                pdb = os.path.join(rdir, stem + ".pdb")
                ST.write_complex_pdb(struct, tchains + [ch], pdb)
                fj = os.path.join(rdir, stem + ".fixed.json")
                with open(fj, "w", newline="\n") as fh:
                    json.dump(P.mpnn_fixed_positions(stem, ch, len(p["seq"]), mut), fh)
                for t in D["temps"]:
                    arm = "t%s_%s" % (t, scope)
                    n = alloc.get(arm, 0)
                    if n <= 0:
                        continue
                    seed = (k * 7919 + sum(map(ord, p["id"])) * 104729 + int(float(t) * 1000)) % 100000
                    spec = dict(label="opt_%s_r%d_%s_%s" % (cfg["name"], k, p["id"], arm), pdb=pdb, stem=stem, chain=ch, fixed_json=fj,
                                num_seqs=n, temp=t, seed=seed, soluble=D["soluble"], backbone_noise=D["backbone_noise"])
                    jobs.append({"ticket": self._dry_check(self.be.submit_design(spec)), "parent": p["id"], "arm": arm, "mutable": mut})
        st["cur"] = {"round": k, "pass": None, "design_jobs": jobs, "alloc": alloc}
        st["phase"] = "design_wait"
        return True, "round %d: %d ProteinMPNN jobs (%d parents x arms %s)" % (k, len(jobs), len(parents), ", ".join("%s=%d" % kv for kv in alloc.items()))

    def _design_wait(self):
        cfg, st = self.st["config"], self.st
        cur = st["cur"]
        states = [self.be.poll(j["ticket"]) for j in cur["design_jobs"]]
        if FAILED in states:
            raise EngineError("a ProteinMPNN job failed (round %d); inspect the job log, then `retry`" % cur["round"])
        if any(s != COMPLETED for s in states):
            return False, "waiting: design %d/%d done" % (states.count(COMPLETED), len(states))
        k = cur["round"]
        seen = set(st["seen"])
        pool, why = [], {}
        for j in cur["design_jobs"]:
            parent = st["designs"][j["parent"]]
            for seq, meta in P.parse_mpnn_fasta(self.be.fetch_design(j["ticket"])):
                r = P.check(seq, parent["seq"], set(j["mutable"]), cfg["constraints"], cfg["select"])
                if r is None and seq in seen:
                    r = "already evaluated"
                if r is None and any(seq == c["seq"] for c in pool):
                    r = "duplicate in batch"
                if r:
                    why[r] = why.get(r, 0) + 1
                    continue
                gs = meta.get("global_score") if meta.get("global_score") is not None else meta.get("score")
                pool.append(dict(seq=seq, rank=-(gs if gs is not None else 0.0), arm=j["arm"], parent=j["parent"], mpnn=meta))
        screen = cfg["screen"].get("predictor")
        budget = cfg["select"].get("screen_budget", 4 * cfg["select"]["predict_budget"]) if screen else cfg["select"]["predict_budget"]
        picked = self._pick_by_arm(pool, budget)
        if not picked:
            raise EngineError("round %d produced no acceptable candidate (rejections: %s). Loosen constraints or raise num_seqs, then `retry`" % (k, why))
        ids = []
        for n, c in enumerate(picked, 1):
            did = I.design_id(cfg["name"], "r%d_%03d" % (k, n))
            st["designs"][did] = dict(id=did, seq=c["seq"], parent=c["parent"], round=k, arm=c["arm"], mpnn=c["mpnn"])
            st["seen"].append(c["seq"])
            ids.append(did)
        cur["cand_ids"] = ids
        cur["pass"] = "screen" if screen else "final"
        cur["predictor"] = screen or cfg["predictor"]
        st["phase"] = "pred_submit"
        return True, "round %d: %d generated, %d kept, %d selected for %s (rejected: %s)" % (
            k, sum(1 for _ in pool) + sum(why.values()), len(pool), len(ids), cur["predictor"], ", ".join("%s=%d" % kv for kv in sorted(why.items())) or "none")

    def _pick_by_arm(self, pool, budget):
        st, D = self.st, self.st["config"]["design"]
        arms = sorted({c["arm"] for c in pool})
        if not arms:
            return []
        want = M.allocate(arms, M.arm_table(st["designs"]), budget, D["arm_floor"])
        chosen = []
        for a in arms:
            c = sorted([x for x in pool if x["arm"] == a], key=lambda x: x["rank"], reverse=True)
            chosen += P.pick(c, want.get(a, 0), self.st["config"]["select"]["min_hamming"])
        rest = sorted([x for x in pool if x not in chosen], key=lambda x: x["rank"], reverse=True)
        chosen += rest[:max(0, budget - len(chosen))]
        return chosen[:budget]

    # ---------------- predict / score
    def _pred_submit(self):
        cfg, st = self.st["config"], self.st
        cur = st["cur"]
        k, ids, pred = cur["round"], cur["cand_ids"], cur["predictor"]
        root = os.path.join(self.dir, "r%d" % k, "inputs_%s" % cur["pass"])
        shutil.rmtree(root, ignore_errors=True)
        size = cfg["predict"]["chunk_size"]
        chunks = [ids[i:i + size] for i in range(0, len(ids), size)]
        cur["predict"] = []
        for ci, ch in enumerate(chunks):
            cdir = os.path.join(root, "chunk%02d" % ci)
            I.write_inputs(cdir, {d: st["designs"][d]["seq"] for d in ch}, cfg["targets"], cfg["binder"]["chain"], pred, cfg["predict"]["seeds"])
            spec = dict(label="opt_%s_r%d_%s_c%02d" % (cfg["name"], k, cur["pass"], ci), predictor=pred, inputs_dir=cdir, targets=cfg["targets"],
                        designs=ch, num_samples=cfg["predict"]["num_samples"], binder_chain=cfg["binder"]["chain"])
            cur["predict"].append({"ticket": self._dry_check(self.be.submit_predict(spec)), "designs": ch})
        st["n_predictions"] += len(ids) * len(cfg["targets"])
        st["phase"] = "pred_wait"
        return True, "round %d: %s prediction of %d designs x %d targets in %d job(s)" % (k, pred, len(ids), len(cfg["targets"]), len(chunks))

    def _pred_wait(self):
        cur = self.st["cur"]
        states = [self.be.poll(p["ticket"]) for p in cur["predict"]]
        if any(s not in (COMPLETED, FAILED) for s in states):
            return False, "waiting: prediction %d/%d jobs done" % (sum(s in (COMPLETED, FAILED) for s in states), len(states))
        for p, s in zip(cur["predict"], states):
            p["ok"] = (s == COMPLETED)
        if not any(p["ok"] for p in cur["predict"]):
            raise EngineError("every prediction job failed in round %d; inspect the job logs, then `retry`" % cur["round"])
        if not all(p["ok"] for p in cur["predict"]):
            self.log("round %d: %d prediction job(s) failed; their designs stay unscored" % (cur["round"], states.count(FAILED)))
        self.st["phase"] = "score_submit"
        return True, "round %d: predictions finished" % cur["round"]

    def _score_submit(self):
        cfg, cur = self.st["config"], self.st["cur"]
        tmap = {t["name"]: (t.get("score_chains") or [i for e in t["entities"] for i in e["ids"]]) for t in cfg["targets"]}   # score_chains: e.g. only the peptide
        spec = dict(label="opt_%s_r%d_%s_score" % (cfg["name"], cur["round"], cur["pass"]), predictor=cur["predictor"],
                    predict_tickets=[p["ticket"] for p in cur["predict"] if p["ok"]], binder_chain=cfg["binder"]["chain"], targets=tmap)
        cur["score_ticket"] = self._dry_check(self.be.submit_score(spec))
        self.st["phase"] = "score_wait"
        return True, "round %d: scoring submitted" % cur["round"]

    @staticmethod
    def _num(row):
        out = {}
        for k, v in row.items():
            try:
                out[k] = None if v in ("", None) else float(v)
            except (TypeError, ValueError):
                out[k] = v
        return out

    def _score_wait(self):
        cfg, st = self.st["config"], self.st
        cur = st["cur"]
        s = self.be.poll(cur["score_ticket"])
        if s == FAILED:
            raise EngineError("the scoring job failed in round %d; inspect its log, then `retry`" % cur["round"])
        if s != COMPLETED:
            return False, "waiting: scoring"
        names = [t["name"] for t in cfg["targets"]]
        per = {}
        for r in self.be.fetch_scores(cur["score_ticket"]):
            per.setdefault(r["design"], {})[r["target"]] = self._num(r)
        ev = {}
        for did in cur["cand_ids"]:
            ev[did] = O.evaluate(per.get(did, {}), cur["predictor"], cfg["objective"], names)
        if cur["pass"] == "screen":
            keep = cfg["screen"].get("keep") or cfg["select"]["predict_budget"]
            order = sorted(cur["cand_ids"], key=lambda d: (ev[d]["objective"] is not None, ev[d]["objective"] or 0), reverse=True)[:keep]
            for did in cur["cand_ids"]:
                st["designs"][did]["screen_obj"] = ev[did]["objective"]
            cur["cand_ids"], cur["pass"], cur["predictor"] = order, "final", cfg["predictor"]
            st["phase"] = "pred_submit"
            return True, "round %d: screen kept %d of %d for %s" % (cur["round"], len(order), len(ev), cfg["predictor"])
        owner = {d: p["ticket"] for p in cur["predict"] if p["ok"] for d in p["designs"]}
        for did in cur["cand_ids"]:
            d = st["designs"][did]
            d["scores"] = per.get(did, {})
            d.update(ev[did])
            d["pred_ticket"] = owner.get(did)
        return self._close_round(cur["round"])

    # ---------------- decide
    def _close_round(self, k):
        cfg, st = self.st["config"], self.st
        stats = M.round_stats(st["designs"], k)
        while len(st["history"]) <= k:
            st["history"].append({"round": len(st["history"]), "n": 0, "best": None})
        st["history"][k] = stats
        m = cfg["monitor"]
        st["assess"] = M.assess(st["history"], m["min_delta"], m["patience"], m["window"])
        st["round"] = k
        st["cur"] = None
        st["phase"] = "idle"
        st["stop_reason"] = M.should_stop(st, cfg, st["assess"]) if k > 0 else None
        self.write_reports()
        b = M.best_design(st["designs"])
        msg = "round %d closed: n=%s best=%s topk_mean=%s status=%s | best so far %s (%s)%s" % (
            k, stats["n"], stats["best"], stats["topk_mean"], st["assess"]["status"], b["id"] if b else None, b["objective"] if b else None,
            " | STOP: " + st["stop_reason"] if st["stop_reason"] else "")
        return True, msg

    # ------------------------------------------------------------------ outputs
    def ranked(self):
        return sorted([d for d in self.st["designs"].values() if d.get("objective") is not None], key=O.rank_key, reverse=True)

    def shortlist(self, n=10, min_hamming=3):
        """Top n by rank, but sequences at least min_hamming apart, so the list is not ten near-copies of one design."""
        return P.pick([{"seq": d["seq"], "d": d} for d in self.ranked()], n, min_hamming)

    def write_reports(self):
        st, cfg = self.st, self.st["config"]
        names = [t["name"] for t in cfg["targets"]]
        rows = []
        p0 = st["designs"]["p0"]["seq"]
        for d in sorted(st["designs"].values(), key=lambda d: (d["round"], d["id"])):
            r = dict(id=d["id"], round=d["round"], parent=d.get("parent"), arm=d.get("arm"), length=len(d["seq"]), his=d["seq"].count("H"),
                     changes_vs_p0=P.hamming(d["seq"], p0), objective=d.get("objective"), gate=int(bool(d.get("gate_pass"))), limiting=d.get("limiting"))
            for t in names:
                for mname in ("ipsae", "pdockq", "iptm", "iface_plddt"):
                    r["%s_%s" % (t, mname)] = (d.get("scores", {}).get(t) or {}).get(mname)
            r["sequence"] = d["seq"]
            rows.append(r)
        with open(os.path.join(self.dir, "designs.csv"), "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        with open(os.path.join(self.dir, "trend.csv"), "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["round", "n", "best", "topk_mean", "median", "frac_beat_parent", "n_gate"], extrasaction="ignore")
            w.writeheader()
            w.writerows(st["history"])
        with open(os.path.join(self.dir, "best.fasta"), "w", newline="\n") as fh:
            for c in self.shortlist(10):
                d = c["d"]
                fh.write(">%s objective=%s gate=%s round=%s\n%s\n" % (d["id"], d["objective"], int(bool(d.get("gate_pass"))), d["round"], d["seq"]))

    def status_text(self):
        st = self.st
        lines = ["campaign %s | phase %s | rounds closed %d of %d | predictions %d%s" % (
            st["config"]["name"], st["phase"], st["round"], st["rounds_target"], st["n_predictions"],
            " | STOPPED: " + st["stop_reason"] if st["stop_reason"] else "")]
        if st.get("error"):
            lines.append("ERROR: %s" % st["error"])
        lines.append("round  n   best    topk_mean  frac_beat_parent  gate")
        for h in st["history"]:
            lines.append("%5s %3s  %-7s %-10s %-17s %s" % (h.get("round"), h.get("n"), h.get("best"), h.get("topk_mean"), h.get("frac_beat_parent"), h.get("n_gate")))
        a = st.get("assess") or {}
        if a:
            lines.append("trend: %s (plateau_rounds=%s, slope=%s)" % (a.get("status"), a.get("plateau_rounds"), a.get("slope")))
        r = self.ranked()
        if r:
            b = r[0]
            base = st["designs"]["p0"].get("objective")
            lines.append("best: %s objective %.4f (baseline %s) gate=%s limiting=%s changes_vs_p0=%d" % (
                b["id"], b["objective"], "%.4f" % base if base is not None else "n/a", b.get("gate_pass"), b.get("limiting"), P.hamming(b["seq"], st["designs"]["p0"]["seq"])))
        tab = M.arm_table(st["designs"])
        if tab:
            lines.append("arms (successes/trials): " + ", ".join("%s %d/%d" % (a, s, n) for a, (s, n) in sorted(tab.items())))
        return "\n".join(lines)

"""Turn per-target prediction metrics into ONE number to optimise. Standard library only.

Per target:  objective_t = sum(w_m * norm(metric_m)) / sum(w_m)  over the metrics that predictor actually reports
             (ESMFold2 gives no PAE, so ipSAE is simply absent and the remaining weights are renormalised).
Across targets: 'min' (weakest link, the default: a cross-reactive binder is only as good as its worst species) or 'mean'.
Gate: every gated metric must clear its threshold on EVERY target (min over targets), e.g. ipsae >= 0.5 and pdockq >= 0.5.
"""

# metric -> divisor that maps it to ~[0, 1]
SCALE = {"ipsae": 1.0, "ipsae_chainmax": 1.0, "pdockq": 1.0, "iptm": 1.0, "ptm": 1.0, "pair_iptm": 1.0, "plddt": 100.0, "iface_plddt": 100.0}

DEFAULT_WEIGHTS = {
    "af3": {"ipsae": 0.35, "iptm": 0.25, "pdockq": 0.20, "iface_plddt": 0.10, "ptm": 0.10},
    "alphafast": {"ipsae": 0.35, "iptm": 0.25, "pdockq": 0.20, "iface_plddt": 0.10, "ptm": 0.10},
    "esmfold2": {"iptm": 0.35, "pdockq": 0.30, "iface_plddt": 0.25, "ptm": 0.10},
}
DEFAULT_GATES = {"af3": {"ipsae": 0.5, "pdockq": 0.5}, "alphafast": {"ipsae": 0.5, "pdockq": 0.5}, "esmfold2": {"pdockq": 0.5, "iface_plddt": 70.0}}


def weights_for(cfg_obj, predictor):
    return dict(cfg_obj.get("weights") or DEFAULT_WEIGHTS.get(predictor, DEFAULT_WEIGHTS["af3"]))


def gates_for(cfg_obj, predictor):
    g = cfg_obj.get("gates")
    return dict(DEFAULT_GATES.get(predictor, {})) if g is None else dict(g)


def target_objective(metrics, weights):
    """metrics: {name: value or None}. Returns None when no weighted metric is available."""
    num = den = 0.0
    for m, w in weights.items():
        v = metrics.get(m)
        if v is None or v == "":
            continue
        num += w * min(1.0, max(0.0, float(v) / SCALE.get(m, 1.0)))
        den += w
    return num / den if den else None


def evaluate(per_target, predictor, cfg_obj, expected_targets):
    """per_target: {target: metrics dict}. Returns the record stored on the design.

    A design missing any expected target (a failed or unfinished prediction) gets objective None: it cannot win by omission.
    """
    w = weights_for(cfg_obj, predictor)
    g = gates_for(cfg_obj, predictor)
    per = {t: target_objective(per_target[t], w) for t in expected_targets if t in per_target}
    if len(per) < len(expected_targets) or any(v is None for v in per.values()):
        return dict(objective=None, per_target=per, gate_pass=False, limiting=None, weak={})
    vals = list(per.values())
    agg = cfg_obj.get("agg", "min")
    if agg == "contrast":
        # specificity: reward the target the binder must hit (pos), subtract the one it must NOT hit (neg).
        # objective = obj_pos - weight * obj_neg; gates apply to pos only (requiring the neg target to pass a gate would reward binding it).
        c = cfg_obj.get("contrast") or {}
        pos, neg, wgt = c.get("pos"), c.get("neg"), float(c.get("weight", 1.0))
        if pos not in per or neg not in per:
            return dict(objective=None, per_target=per, gate_pass=False, limiting=None, weak={})
        obj = per[pos] - wgt * per[neg]
        expected_targets = [pos]
    else:
        obj = min(vals) if agg == "min" else sum(vals) / len(vals)
    weak = {}
    for m in set(list(g) + list(w)):
        xs = [float(per_target[t][m]) for t in expected_targets if per_target[t].get(m) not in (None, "")]
        if len(xs) == len(expected_targets):
            weak[m] = min(xs)
    gate = all(weak.get(m, -1.0) >= thr for m, thr in g.items())
    limiting = pos if agg == "contrast" else min(per, key=lambda t: per[t])
    return dict(objective=round(obj, 5), per_target={t: round(v, 5) for t, v in per.items()}, gate_pass=bool(gate), limiting=limiting,
                weak={m: round(v, 4) for m, v in weak.items()})


def rank_key(rec):
    """Higher is better: gate-passers first, then objective. Designs without an objective sort last."""
    return (1 if rec.get("gate_pass") else 0, rec["objective"] if rec.get("objective") is not None else -1.0)

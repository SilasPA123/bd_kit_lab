"""Is the quality going up or down, and where should the next round spend its budget? Standard library only.

Every candidate remembers the 'arm' that produced it (an arm = a sampling setting, here temperature x scope) and its parent.
A candidate is a SUCCESS when its objective beats its parent's. Arms that succeed more often get a larger share of the next
round (Laplace-smoothed, with an exploration floor so no arm is ever starved), which is how the module "prioritises what improves the
statistics" without any tuning by hand.
"""
from .objective import rank_key


def scored(designs, round_n=None):
    return [d for d in designs.values() if d.get("objective") is not None and (round_n is None or d["round"] == round_n)]


def best_design(designs):
    c = scored(designs)
    return max(c, key=rank_key) if c else None


def round_stats(designs, round_n, topk=5):
    c = sorted(scored(designs, round_n), key=rank_key, reverse=True)
    if not c:
        return dict(round=round_n, n=0, best=None, topk_mean=None, median=None, frac_beat_parent=None, n_gate=0)
    objs = [d["objective"] for d in c]
    top = objs[:topk]
    beat = [d["objective"] > designs[d["parent"]]["objective"] for d in c if d.get("parent") in designs and designs[d["parent"]].get("objective") is not None]
    return dict(round=round_n, n=len(c), best=max(objs), topk_mean=round(sum(top) / len(top), 5), median=sorted(objs)[len(objs) // 2],
                frac_beat_parent=round(sum(beat) / len(beat), 3) if beat else None, n_gate=sum(1 for d in c if d.get("gate_pass")))


def assess(history, min_delta=0.005, patience=2, window=3):
    """history: list of round_stats dicts in order (round 0 = baseline). Returns status and the numbers behind it.

    improving: the best so far rose by >= min_delta within the last `patience` rounds
    plateau:   no such rise for `patience` rounds
    declining: the last round's top-k mean fell versus the previous one AND the least-squares slope over `window` rounds is negative
               (the best so far is never lost: parents are always drawn from the global ranking)
    """
    rows = [h for h in history if h.get("best") is not None]
    if len(rows) < 2:
        return dict(status="start", plateau_rounds=0, slope=None, best=rows[-1]["best"] if rows else None)
    best_so_far, run, since = [], -1.0, 0
    for h in rows:
        if h["best"] > run + min_delta:
            run, since = h["best"], 0
        else:
            since += 1
        best_so_far.append(run)
    plateau_rounds = since
    tm = [h["topk_mean"] for h in rows[-window:] if h.get("topk_mean") is not None]
    slope = None
    if len(tm) >= 2:
        xs = list(range(len(tm)))
        mx, my = sum(xs) / len(xs), sum(tm) / len(tm)
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, tm)) / sum((x - mx) ** 2 for x in xs)
    if plateau_rounds >= patience:
        status = "plateau"
    elif slope is not None and slope < 0 and len(tm) >= 2 and tm[-1] < tm[-2]:
        status = "declining"
    else:
        status = "improving"
    return dict(status=status, plateau_rounds=plateau_rounds, slope=None if slope is None else round(slope, 5), best=best_so_far[-1])


def arm_table(designs):
    """arm -> (successes, trials) over every scored candidate that has a scored parent."""
    t = {}
    for d in scored(designs):
        p = designs.get(d.get("parent"))
        if not d.get("arm") or p is None or p.get("objective") is None:
            continue
        s, n = t.get(d["arm"], (0, 0))
        t[d["arm"]] = (s + (1 if d["objective"] > p["objective"] else 0), n + 1)
    return t


def allocate(arms, table, total, floor_frac=0.1):
    """Split `total` sequences over `arms` in proportion to the Laplace-smoothed success rate, never below floor_frac each."""
    if not arms:
        return {}
    rate = {a: (table.get(a, (0, 0))[0] + 1.0) / (table.get(a, (0, 0))[1] + 2.0) for a in arms}
    s = sum(rate.values())
    floor = max(1, int(total * floor_frac))
    raw = {a: max(floor, int(round(total * rate[a] / s))) for a in arms}
    # trim or pad the best arm so the total is exact
    diff = total - sum(raw.values())
    order = sorted(arms, key=lambda a: -rate[a])
    i = 0
    while diff != 0:
        a = order[i % len(order)]
        if diff > 0:
            raw[a] += 1
            diff -= 1
        elif raw[a] > floor:
            raw[a] -= 1
            diff += 1
        i += 1
        if i > 10 * (total + len(arms)):
            break
    return raw


def should_stop(state, cfg, status):
    """Reason string, or None. Called after a round closes."""
    m = cfg["monitor"]
    done = state["round"]
    best = best_design(state["designs"])
    if m.get("target_objective") is not None and best and best["objective"] >= m["target_objective"]:
        return "target_objective reached"
    if m.get("max_predictions") and state.get("n_predictions", 0) >= m["max_predictions"]:
        return "prediction budget used"
    if done >= state["rounds_target"]:
        return "round budget used (%d)" % state["rounds_target"]
    if m.get("stop_on_plateau") and done >= m.get("min_rounds", 2) and status["status"] == "plateau":
        return "plateau for %d rounds" % status["plateau_rounds"]
    return None

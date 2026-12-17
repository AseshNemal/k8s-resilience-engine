"""Stage 5 for one application: Candidate Generation, Feasibility Check, What-if Copy, then every failure set
followed through Node Failure, Survival at Failure, Rescheduling, Pressure Check and Survival after
Rescheduling, then Scoring and Ranking; and cluster changes tested the same way on a copy of the cluster.

Failure sets follow stage 4's plan (every set of 1, 2, … workers within its budget). Combinations of
Deployment changes are tried at every size, skipped only when the answer is already known. Nothing here
reads the cluster or changes it.
"""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict
from itertools import combinations
from time import perf_counter

from extension_v2.engine.prediction.scenarios import plan as plan_sets
from extension_v2.engine.recommendation.candidates import STRATEGIES, generate
from extension_v2.engine.recommendation.cluster_changes import CLUSTER
from extension_v2.engine.recommendation.feasibility import CHECKS
from extension_v2.engine.recommendation.model import Model
from extension_v2.engine.recommendation.ranking import HEADROOM, key, peak_one, rank, score
from extension_v2.engine.recommendation.rescheduling import simulate
from extension_v2.engine.recommendation.what_if import copy_state, what_if

STEPS = ("Candidate Generation", "Feasibility Check", "What-if Copy", "Node Failure", "Survival at Failure", "Rescheduling",
         "Pressure Check", "Survival after Rescheduling", "Scoring", "Ranking")


def _sets(n: int, budget: int) -> list[list[int]]:
    p = plan_sets(n, budget)
    return [list(c) for size in range(1, p.max_failed + 1) for c in combinations(range(n), size)]


def recommend(model: Model, *, budget: int, worst_case: bool, off: frozenset[str] = frozenset(),
              progress: Callable[[str, str, int, int], None] | None = None) -> dict:
    """``progress(step, candidate, tested, failures)`` is called as each candidate is tested."""
    t0 = perf_counter()
    sets = _sets(len(model.workers), budget)
    sims, tested, phase = 0, 0, "Testing today's placement"

    def test(c: dict, m: Model) -> dict:
        nonlocal sims, tested
        tested += 1
        if c["r"]["ok"]:
            c["res"] = [simulate(m, c["r"], f, worst_case) for f in sets]
            sims += len(sets)
            c["score"] = score(c["res"])
            c["pods"] = sum(1 for s in c["r"]["steps"] if s.get("to") is not None and s.get("from") is None)
            c["unknown"] = sum(1 for k in c["r"]["checks"] if k["s"] == "unk")
        if progress:
            progress(phase, c["label"] if c["r"]["ok"] else f"{c['label']} (not feasible)", tested, sims)
        return c

    base = test({"kind": "BASELINE", "changes": [], "label": "Now",
                 "r": {"ok": True, "pods": deepcopy(model.pods), "st": copy_state(model), "checks": [], "steps": []}}, model)
    cands = [base]
    phase = "Testing Deployment changes"
    gen = generate(model, off)
    by_key: dict[str, dict] = {}
    for g in gen:
        c = test({"kind": g["kind"], "changes": [g], "label": model.services[g["svc"]].name, "why": g["why"], "r": what_if(model, [g], off)}, model)
        cands.append(c)
        by_key[str(g["svc"])] = c
    feasible = [g for g in gen if by_key[str(g["svc"])]["r"]["ok"]]

    def full(c: dict) -> bool:
        return "score" in c and c["score"]["aNow"] == c["score"]["aOf"]

    layer, combos, pruned = [[g] for g in feasible], 0, 0
    for _ in range(2, len(feasible) + 1):
        nxt = []
        for group in layer:
            for g in feasible:
                if g["svc"] <= group[-1]["svc"]:
                    continue
                s2 = [*group, g]
                parts = [",".join(str(c["svc"]) for j, c in enumerate(s2) if j != i) for i in range(len(s2))]
                if any(by_key.get(p) is None or not by_key[p]["r"]["ok"] or full(by_key[p]) for p in parts):
                    pruned += 1
                    continue
                c = test({"kind": "COMBINATION", "changes": s2, "label": " + ".join(model.services[x["svc"]].name for x in s2),
                          "r": what_if(model, s2, off)}, model)
                cands.append(c)
                by_key[",".join(str(x["svc"]) for x in s2)] = c
                nxt.append(s2)
                combos += 1
        layer = nxt
    ranked = rank([c for c in cands if c["kind"] != "BASELINE"], base)
    for i, c in enumerate(ranked):
        c["rank"] = i + 1

    # Cluster changes. A size ladder is simulated in full and sized for N+1: the smallest size with the best
    # result when one worker fails, keeping survivors under HEADROOM if any size can.
    cluster_gen = [{**g, "kind": s.id} for s in CLUSTER if s.id not in off for g in s.gen(model, base["res"])]

    def one(c: dict) -> tuple:
        p = peak_one(c)
        return (c["score"]["sNow"], c["score"]["sAfter"], 1 if p <= HEADROOM else -p)

    def try_cluster(g: dict, changes: list[dict], label) -> dict:
        tried, best = [], None
        for v in g.get("variants") or [{"apply": g["apply"]}]:
            m2 = deepcopy(model)
            v["apply"](m2)
            r = what_if(m2, changes, off)
            own = [{**k, "id": g["kind"], "name": "Fits after the change" if i else next(s.name for s in CLUSTER if s.id == g["kind"]), "svc": -1}
                   for i, k in enumerate(g["checks"](m2))]
            info = {x: g[x] for x in ("labels", "w", "list", "svcs") if x in g}
            c = test({"kind": g["kind"], "group": "cluster", "g": info, "v": {x: v[x] for x in ("size", "cpu", "g") if x in v}, "model": m2,
                      "changes": changes, "touch": g.get("touch", []), "why": g["why"], "title": g["label"](v), "label": label(g["label"](v)),
                      "r": {**r, "ok": r["ok"] and not any(k["s"] == "fail" for k in own), "checks": own + r["checks"]}}, m2)
            tried.append(c)
            if c["r"]["ok"] and (best is None or one(c) > one(best)):
                best = c
        pick = best or tried[0]
        if len(tried) > 1:
            pct = lambda a, b: f"{round(100 * a / b)}%" if b else "—"  # noqa: E731
            pick["tried"] = " · ".join(
                f"{c['v']['size']}: " + (f"1 down {pct(c['score']['sAfter'], c['score']['sOf'])}, peak {round(100 * peak_one(c))}%, all sets {pct(c['score']['aAfter'], c['score']['aOf'])}"
                                         if c["r"]["ok"] else "✗") + (" ← kept" if c is pick else "") for c in tried)
        return pick

    phase = "Testing cluster changes"
    cluster = [try_cluster(g, [], lambda x: x) for g in cluster_gen]
    lead = ranked[0] if ranked else None
    if lead:
        cluster += [try_cluster(g, lead["changes"], lambda x: f"{x} + {lead['label']}") for g, c in zip(cluster_gen, list(cluster)) if c["r"]["ok"]]
    cands += cluster
    # Paired with the lead Deployment change, a cluster change must beat that change alone, or it adds nothing.
    ranked_cluster = rank([c for c in cluster if not c["changes"] or key(c) > key(lead)], base)
    for i, c in enumerate(ranked_cluster):
        c["rank"] = f"K{i + 1}"
    if progress:
        progress("Ranking", f"{len(ranked)} Deployment changes · {len(ranked_cluster)} cluster changes improve on today", tested, sims)

    required = model.required()
    guards = [i for i, s in enumerate(model.services) if i in required and len(s.deploys) == 1 and s.deploys[0].pdb is False
              and sum(1 for p in model.pods if p.svc == i) >= 2]
    best_effort = [i for i in sorted(required) if any(d.qos == "BestEffort" for d in model.services[i].deploys)]
    stuck = sorted({p["svc"] for r in base["res"] if len(r["fail"]) == 1 for p in r["snaps"][-1]["stuck"]})
    index = {id(c): i for i, c in enumerate(cands)}
    return {
        "steps": list(STEPS), "sets": sets, "cands": [_out(c) for c in cands], "gen": gen, "feasible": feasible,
        "combos": combos, "pruned": pruned, "sims": sims, "ranked": [index[id(c)] for c in ranked],
        "clusterGen": [{"kind": g["kind"]} for g in cluster_gen], "rankedCluster": [index[id(c)] for c in ranked_cluster],
        "guards": guards, "bestEffort": best_effort, "stuck": stuck, "worstCase": worst_case, "headroom": HEADROOM,
        "strategies": [{"id": s.id, "name": s.name, "note": s.note} for s in STRATEGIES],
        "clusterStrategies": [{"id": s.id, "name": s.name, "note": s.note} for s in CLUSTER],
        "checks": [{"id": k.id, "name": k.name, "group": k.group} for k in CHECKS],
        "ms": round((perf_counter() - t0) * 1000, 2),
    }


def _ratio(values: list) -> list:
    return [None if v is None else round(v, 3) for v in values]


def _compact(res: dict) -> dict:
    """Pods in a snapshot by id (the order of the copy's pods that were not moved); the page expands them."""
    ids = lambda xs: [p["id"] for p in xs]  # noqa: E731
    why = lambda xs: [[p["id"], p["why"]] for p in xs]  # noqa: E731
    snaps = [{**{k: v for k, v in sn.items() if k not in ("running", "gone", "pending", "stuck", "unknown", "placed", "evicted", "mem", "cpu")},
              "run": [[p["id"], p["w"], int(p["resched"])] for p in sn["running"]],
              "gone": [[p["id"], p["w"], p["why"][0]] for p in sn["gone"]],
              "pending": why(sn["pending"]), "stuck": why(sn["stuck"]), "unknown": why(sn["unknown"]),
              "placed": ids(sn.get("placed", [])), "evicted": ids(sn.get("evicted", [])), "mem": _ratio(sn["mem"]), "cpu": _ratio(sn["cpu"])}
             for sn in res["snaps"]]
    return {**{k: v for k, v in res.items() if k not in ("snaps", "gone")}, "peakMem": round(res["peakMem"], 3), "snaps": snaps}


def _out(c: dict) -> dict:
    r = c["r"]
    out = {k: v for k, v in c.items() if k not in ("r", "model", "res")}
    if "res" in c:
        out["res"] = [_compact(x) for x in c["res"]]
    out["r"] = {"ok": r["ok"], "checks": r["checks"], "steps": r["steps"], "pods": [asdict(p) for p in r["pods"]],
                "st": {"use": r["st"]["use"]}}
    if "model" in c:
        out["model"] = model_dict(c["model"])
    return out


def model_dict(m: Model) -> dict:
    return asdict(m)

"""One failure set, followed through what Kubernetes does next (Member 4's model; stage 4 is unchanged):

1. Survival at Failure: the pods on the failed workers are lost, and stage 4's own Service and Workflow
   Survival decide what works at that moment.
2. Rescheduling: after the not-ready toleration (300 s by default) the controllers create replacements and
   the scheduler places each where its requests, taints, node selector and pod slots allow, on the roomiest
   worker (LeastAllocated), apart from its siblings. Other workloads from the failed workers compete for the
   same room in 20 equal parts and go first (worst case for this application). A StatefulSet pod or a pod with
   a volume bound to the failed node waits. A pod of a priority Service that fits nowhere preempts other
   workloads.
3. Pressure Check: a worker whose memory use passes allocatable gets MemoryPressure (no new pods) and the
   kubelet evicts: BestEffort, then Burstable pods using most above their request, then other workloads
   (``expected`` model only), then the rest; priority Services come after other workloads. A worker still
   above its capacity is treated as NotReady and its pods move too. Rounds repeat until nothing moves.

Unknown facts (requests, capacity, use not read) give ``unknown`` pods, never a placement.
"""

from extension_v2.engine.prediction.node_failure_simulator import simulate_node_failure
from extension_v2.engine.prediction.service_survival import calculate_service_survival
from extension_v2.engine.recommendation.feasibility import selects, tolerated
from extension_v2.engine.recommendation.model import Model
from extension_v2.engine.topology.discovery import PlacedPod, ServicePlacement, Topology

EVICT_AFTER_S = 300
PARTS = 20
MAX_ROUNDS = 50


def _rank(qos: str | None) -> int:
    return 0 if qos == "BestEffort" else 2 if qos == "Guaranteed" else 1


def at_once(model: Model, pods: list, fail: list[int]) -> tuple[list[str], list[int], list[int], list[int], dict]:
    """Stage 4's rule on the copy: per Service its state, then which workflows fail and what they miss."""
    names = [w.name for w in model.workers]
    topo = Topology(model.app, tuple(ServicePlacement(s.name, tuple(
        PlacedPod(p.name, names[p.w], True, "Running", None) for p in pods if p.svc == si and not p.moved))
        for si, s in enumerate(model.services)), (), ())
    states = [o.state for o in calculate_service_survival(simulate_node_failure(topo, {names[w] for w in fail}))]
    down = [i for i, x in enumerate(states) if x == "down"]
    degraded = [i for i, x in enumerate(states) if x == "degraded"]
    ds = set(down)
    failed = [i for i, w in enumerate(model.workflows) if any(s in ds for s in w.req)]
    missing = {i: [s for s in model.workflows[i].req if s in ds] for i in failed}
    return states, down, degraded, failed, missing


def simulate(model: Model, r: dict, fail: list[int], worst_case: bool) -> dict:
    N = len(model.workers)
    down = set(fail)
    free = {k: list(r["st"][k]) for k in ("cpu", "mem", "slots")}
    use = [dict(u) if u else None for u in r["st"]["use"]]
    pressure = {i for i, w in enumerate(model.workers) if w.pressure}
    overloaded: set[int] = set()
    pri = set(model.priority)

    def info(p: dict):
        d = model.services[p["svc"]].deploys[p["dep"]]
        return d, d.cpu, d.mem

    running = [{"name": p.name, "svc": p.svc, "dep": p.dep, "w": p.w, "id": i, "sim": p.sim, "resched": False}
               for i, p in enumerate(q for q in r["pods"] if not q.moved)]
    gone = [{**p, "why": "Lost"} for p in running if p["w"] in down]
    running = [p for p in running if p["w"] not in down]
    others_on = [None if i in down or not w.other else dict(w.other) for i, w in enumerate(model.workers)]
    queue = [dict(p) for p in gone]
    others_q = [model.workers[w].other for w in fail]
    pending, stuck, unknown = [], [], []
    st = {"othersPending": {"cpu": 0.0, "mem": 0.0}, "othersUnknown": False, "othersEvicted": 0.0}
    snaps = []

    def alive(w: int) -> bool:
        return w not in down and bool(model.workers[w].ready)

    def roomy(w: int) -> float:
        wk = model.workers[w]
        return (free["cpu"][w] or 0) / ((wk.cpu or {}).get("alloc") or 1) + (free["mem"][w] or 0) / ((wk.mem or {}).get("alloc") or 1)

    def snap(kind: str, **extra) -> dict:
        ratio = lambda key: [use[i][key] / getattr(w, key)["alloc"] if use[i] and getattr(w, key) else None for i, w in enumerate(model.workers)]  # noqa: E731
        return {"kind": kind, "running": [dict(p) for p in running], "gone": list(gone), "pending": list(pending), "stuck": list(stuck),
                "unknown": list(unknown), "mem": ratio("mem"), "cpu": ratio("cpu"), "pressure": sorted(pressure), "overloaded": sorted(overloaded),
                "down": sorted(down), "others": dict(st["othersPending"]), "othersUnknown": st["othersUnknown"], "othersEvicted": st["othersEvicted"], **extra}

    def move_others(o: dict | None) -> None:
        if o is None:
            st["othersUnknown"] = True
            return
        if not o["cpu"] and not o["mem"]:
            return
        part = {k: v / PARTS for k, v in o.items()}
        cand = [i for i in range(N) if alive(i) and i not in pressure and model.workers[i].taints == []]
        if any(free["cpu"][w] is None or free["mem"][w] is None for w in cand):
            st["othersUnknown"] = True
        for _ in range(PARTS):
            fits = [w for w in cand if free["cpu"][w] is not None and free["mem"][w] is not None
                    and free["cpu"][w] >= part["cpu"] - 1e-9 and free["mem"][w] >= part["mem"] - 1e-9]
            if not fits:
                st["othersPending"]["cpu"] += part["cpu"]
                st["othersPending"]["mem"] += part["mem"]
                continue
            w = max(fits, key=roomy)
            free["cpu"][w] -= part["cpu"]
            free["mem"][w] -= part["mem"]
            if use[w]:
                use[w]["cpu"] += part["useCpu"]
                use[w]["mem"] += part["useMem"]
            t = others_on[w] = others_on[w] or {"cpu": 0.0, "mem": 0.0, "useCpu": 0.0, "useMem": 0.0}
            for k in t:
                t[k] += part[k]

    def take_from_others(w: int, f: float) -> None:
        o = others_on[w]
        p = {k: f * v for k, v in o.items()}
        for k in o:
            o[k] -= p[k]
        free["cpu"][w] += p["cpu"]
        free["mem"][w] += p["mem"]
        if use[w]:
            use[w]["cpu"] -= p["useCpu"]
            use[w]["mem"] -= p["useMem"]
        st["othersEvicted"] += p["mem"]
        others_q.append(p)

    def preempt(d, cpu, mem) -> int | None:
        for w in range(N):
            o, wk = others_on[w], model.workers[w]
            if not alive(w) or not o or not o["cpu"] or w in pressure or tolerated(wk, d) is False or selects(wk, d) is False:
                continue
            if (free["slots"][w] if free["slots"][w] is not None else 1) < 1 or None in (cpu, mem, free["cpu"][w], free["mem"][w]):
                continue
            f = max(0.0, (cpu - free["cpu"][w]) / o["cpu"], (mem - free["mem"][w]) / o["mem"] if o["mem"] else 0.0)
            if f <= 1:
                take_from_others(w, f)
                return w
        return None

    def fits(w: int, d, cpu, mem) -> tuple[bool | None, str]:
        wk = model.workers[w]
        if w in pressure:
            return False, f"{wk.name}: {(wk.pressure or ['memory pressure'])[0] if w not in overloaded else 'overloaded'}"
        t, s = tolerated(wk, d), selects(wk, d)
        if t is False:
            return False, f"{wk.name}: tainted"
        if s is False:
            return False, f"{wk.name}: selector"
        if free["slots"][w] is not None and free["slots"][w] < 1:
            return False, f"{wk.name}: max pods"
        if cpu is not None and free["cpu"][w] is not None and free["cpu"][w] < cpu:
            return False, f"{wk.name}: {max(0, round(free['cpu'][w]))}m CPU free"
        if mem is not None and free["mem"][w] is not None and free["mem"][w] < mem:
            return False, f"{wk.name}: {max(0, round(free['mem'][w]))}Mi free"
        if None in (t, s, free["slots"][w], cpu, free["cpu"][w], mem, free["mem"][w]):
            return None, f"{wk.name}: not read"
        return True, ""

    for rnd in range(MAX_ROUNDS):
        if not queue and not others_q:
            break
        retry, st["othersPending"] = st["othersPending"], {"cpu": 0.0, "mem": 0.0}
        if retry["cpu"] or retry["mem"]:
            others_q.append({"cpu": retry["cpu"], "mem": retry["mem"], "useCpu": 0.0, "useMem": 0.0})
        batch, others_q = others_q, []
        for o in batch:
            move_others(o)
        pending, placed = [], []
        queue.sort(key=lambda p: (-(info(p)[1] or 0), p["name"]))
        for p in queue:
            d, cpu, mem = info(p)
            if d.kind == "StatefulSet":
                stuck.append({**p, "why": "StatefulSet waits until the node is removed"})
                continue
            if d.volume in ("pvc-rwo", "local-path"):
                stuck.append({**p, "why": "volume still bound to the failed node"})
                continue
            if d.kind is None or d.volume is None:
                unknown.append({**p, "why": "kind or volumes not read"})
                continue
            sure, why, maybe = [], [], False
            for w in range(N):
                if not alive(w):
                    continue
                good, reason = fits(w, d, cpu, mem)
                if good:
                    sure.append(w)
                else:
                    maybe = maybe or good is None
                    why.append(reason)
            if not sure and not maybe and p["svc"] in pri:
                w = preempt(d, cpu, mem)
                if w is not None:
                    sure.append(w)
            if not sure:
                (unknown if maybe else pending).append({**p, "why": " · ".join(why) or "no worker left"})
                continue
            same = lambda w: sum(1 for q in running if q["svc"] == p["svc"] and q["w"] == w)  # noqa: E731
            to = sorted(sure, key=lambda w: (same(w), -roomy(w)))[0]
            q = {**p, "w": to, "resched": True}
            running.append(q)
            placed.append(q)
            free["cpu"][to] -= cpu
            free["mem"][to] -= mem
            free["slots"][to] -= 1
            if use[to] is not None:
                if d.use:
                    use[to]["cpu"] += d.use["cpu"]
                    use[to]["mem"] += d.use["mem"]
                else:
                    use[to] = None
        snaps.append(snap("place", placed=placed, round=rnd))

        nxt, evicted = [], []
        for w in range(N):
            wk = model.workers[w]
            if not alive(w) or not use[w] or not wk.mem or use[w]["mem"] <= wk.mem["alloc"]:
                continue
            pressure.add(w)

            def over(p: dict) -> float:
                d = info(p)[0]
                return (d.use["mem"] if d.use else 0) - (d.mem or 0)
            mine = [{"p": p, "r": _rank(info(p)[0].qos), "o": over(p)} for p in running if p["w"] == w]
            lo = [x for x in mine if x["p"]["svc"] not in pri]
            hi = [x for x in mine if x["p"]["svc"] in pri]
            tier = lambda xs: [x for x in xs if x["r"] == 0] + sorted([x for x in xs if x["r"] == 1 and x["o"] > 0], key=lambda x: -x["o"])  # noqa: E731
            order = tier(lo) + ([] if worst_case else [{"others": True}]) + tier(hi) \
                + [x for x in mine if x["r"] == 1 and x["o"] <= 0] + [x for x in mine if x["r"] == 2]
            for x in order:
                if use[w]["mem"] <= wk.mem["alloc"]:
                    break
                if x.get("others"):
                    o = others_on[w]
                    if o and o["useMem"]:
                        take_from_others(w, min(1.0, (use[w]["mem"] - wk.mem["alloc"]) / o["useMem"]))
                    continue
                p = x["p"]
                d, cpu, mem = info(p)
                running = [q for q in running if q is not p]
                if d.use:
                    use[w]["cpu"] -= d.use["cpu"]
                    use[w]["mem"] -= d.use["mem"]
                free["cpu"][w] += cpu or 0
                free["mem"][w] += mem or 0
                free["slots"][w] += 1
                gone.append({**p, "why": "Evicted"})
                evicted.append(p)
                nxt.append({**p, "resched": False})
            if use[w]["mem"] > (wk.mem["cap"] or wk.mem["alloc"]):
                down.add(w)
                overloaded.add(w)
                for p in [q for q in running if q["w"] == w]:
                    gone.append({**p, "why": "Lost"})
                    nxt.append({**p, "resched": False})
                running = [q for q in running if q["w"] != w]
                others_q.append(others_on[w])
                others_on[w] = None
        snaps.append(snap("press", evicted=evicted, round=rnd))
        if not nxt and not others_q:
            break
        queue = nxt + pending
    if not snaps:
        snaps += [snap("place", placed=[], round=0), snap("press", evicted=[], round=0)]

    # Outcome: at once (stage 4's rule) and after rescheduling.
    states, svc_down, degraded, failed, missing = at_once(model, r["pods"], fail)
    fin = snaps[-1]
    after = [0] * len(model.services)
    for p in fin["running"]:
        after[p["svc"]] += 1
    unk_svc = {p["svc"] for p in fin["unknown"]}
    svc = ["ok" if after[s] and states[s] != "down" else "recovers" if after[s] else "unknown" if s in unk_svc else "lost"
           for s in range(len(model.services))]
    wf_after = []
    for w in model.workflows:
        x = [svc[s] for s in w.req]
        wf_after.append("fails" if "lost" in x else "unknown" if "unknown" in x else "recovers" if "recovers" in x else "ok")
    wt = [w.weight for w in model.workflows] if model.workflows else [1] * len(model.services)
    units = sum(wt)
    ok_now = units - sum(wt[i] for i in failed) if model.workflows else units - len(svc_down)
    states_after = wf_after if model.workflows else ["fails" if x == "lost" else x for x in svc]
    ok_after = sum(wt[i] for i, x in enumerate(states_after) if x in ("ok", "recovers"))
    unk_after = sum(wt[i] for i, x in enumerate(states_after) if x == "unknown")
    short = {"cpu": sum(model.services[p["svc"]].deploys[p["dep"]].cpu or 0 for p in fin["pending"]) + fin["others"]["cpu"],
             "mem": sum(model.services[p["svc"]].deploys[p["dep"]].mem or 0 for p in fin["pending"]) + fin["others"]["mem"]}
    peak = [v for s in snaps for i, v in enumerate(s["mem"]) if v is not None and i not in s["down"]]
    return {"fail": list(fail), "lostIds": sorted({p["id"] for p in gone if p["w"] in fail and p["why"] == "Lost"}), "gone": gone, "snaps": snaps,
            "svc": svc, "wfAfter": wf_after, "down": svc_down, "degraded": degraded, "failed": failed,
            "missing": {str(i): v for i, v in missing.items()}, "okNow": ok_now, "okAfter": ok_after, "unkAfter": unk_after,
            "units": units, "short": short, "peakMem": max(peak, default=0)}

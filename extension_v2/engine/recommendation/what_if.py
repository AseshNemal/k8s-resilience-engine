"""What-if Copy: applies changes one after another to a copy of the placement, running every feasibility
check before each one, so a later change sees the room an earlier one used. The model is never changed.
"""

from copy import deepcopy

from extension_v2.engine.recommendation.feasibility import CHECKS, Context
from extension_v2.engine.recommendation.model import Model, Pod


def copy_state(model: Model) -> dict:
    q = model.quota
    return {
        "pods": deepcopy(model.pods),
        "cpu": [w.cpu["alloc"] - w.cpu["req"] if w.cpu else None for w in model.workers],
        "mem": [w.mem["alloc"] - w.mem["req"] if w.mem else None for w in model.workers],
        "slots": [w.pods["max"] - w.pods["used"] if w.pods else None for w in model.workers],
        "use": [dict(w.use) if w.use else None for w in model.workers],
        "quota": dict(q) if q else q,
    }


def what_if(model: Model, changes: list[dict], off: frozenset[str]) -> dict:
    """``ok`` False when a check fails; ``steps`` say where each change put its pod."""
    st, checks, steps = copy_state(model), [], []
    for ch in changes:
        d = model.services[ch["svc"]].deploys[0]
        mine = [p for p in st["pods"] if p.svc == ch["svc"] and not p.moved]
        has = {p.w for p in mine}
        x = Context(model, ch, d, st, [i for i in range(len(model.workers)) if i not in has])
        for k in CHECKS:
            if k.id in off or not k.when(ch):
                continue
            r = k.run(x)
            checks.append({**r, "id": k.id, "name": k.name, "svc": ch["svc"]})
            if r["s"] == "fail":
                return {"ok": False, "checks": checks, "steps": steps, "pods": st["pods"], "st": st}
        if ch["kind"] == "ZONE_SPREAD":
            steps.append({"svc": ch["svc"]})
            continue
        known = all(st["cpu"][w] is not None for w in x.targets)
        load = lambda w: sum(1 for p in st["pods"] if p.w == w and not p.moved)  # noqa: E731
        to = sorted(x.targets, key=lambda w: -st["cpu"][w] if known else load(w))[0]

        def add_use(w: int, sign: int) -> None:
            if st["use"][w] and d.use:
                st["use"][w]["cpu"] += sign * d.use["cpu"]
                st["use"][w]["mem"] += sign * d.use["mem"]

        if ch["kind"] == "TOPOLOGY_SPREAD":
            seen, crowded = set(), None
            for p in mine:
                if p.w in seen:
                    crowded = p
                    break
                seen.add(p.w)
            crowded.moved = True
            steps.append({"svc": ch["svc"], "from": crowded.w, "to": to})
            for key, v in (("cpu", d.cpu), ("mem", d.mem)):
                if st[key][crowded.w] is not None and v is not None:
                    st[key][crowded.w] += v
            if st["slots"][crowded.w] is not None:
                st["slots"][crowded.w] += 1
            add_use(crowded.w, -1)
        else:
            steps.append({"svc": ch["svc"], "to": to})
        st["pods"].append(Pod(f"{d.name}-new", ch["svc"], 0, to, sim=True))
        for key, v in (("cpu", d.cpu), ("mem", d.mem)):
            if st[key][to] is not None and v is not None:
                st[key][to] -= v
        if st["slots"][to] is not None:
            st["slots"][to] -= 1
        add_use(to, 1)
        q = st["quota"]
        if q and ch["kind"] != "TOPOLOGY_SPREAD":
            for key, v in (("pods", 1), ("cpu", d.cpu), ("mem", d.mem)):
                if q[key] is not None:
                    q[key] -= v or 0
    return {"ok": True, "checks": checks, "steps": steps, "pods": st["pods"], "st": st}

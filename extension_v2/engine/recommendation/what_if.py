"""What-if Copy: applies changes one after another to a copy of the placement, running every feasibility
check before each one, so a later change sees the room an earlier one used. The model is never changed.
"""

from copy import deepcopy

from extension_v2.engine.recommendation.feasibility import CHECKS, Context
from extension_v2.engine.recommendation.model import Model, Pod


def copy_state(model: Model) -> dict:
    """Copy placement and available scheduling resources."""
    q = model.quota
    return {
        "pods": deepcopy(model.pods),
        "cpu": [w.cpu["alloc"] - w.cpu["req"] if w.cpu else None for w in model.workers],
        "mem": [w.mem["alloc"] - w.mem["req"] if w.mem else None for w in model.workers],
        "slots": [w.pods["max"] - w.pods["used"] if w.pods else None for w in model.workers],
        "use": [dict(w.use) if w.use else None for w in model.workers],
        "quota": dict(q) if q else q,
    }


def what_if(model: Model, changes: list[dict]) -> dict:
    """``ok`` False when a check fails; ``steps`` say where each change put its pod."""
    st, checks, steps = copy_state(model), [], []
    for ch in changes:
        d = model.services[ch["svc"]].deploys[0]
        mine = [p for p in st["pods"] if p.svc == ch["svc"] and not p.moved]
        zone = ch["kind"] == "ZONE_SPREAD"

        def domain(w: int):
            worker = model.workers[w]
            return worker.zone if zone else (worker.labels or {}).get("kubernetes.io/hostname")

        used, moves = set(), []
        for pod in mine:
            value = domain(pod.w)
            if not value or value in used or not model.workers[pod.w].ready:
                moves.append(pod)
            else:
                used.add(value)
        if ch["kind"] in ("REPLICA_INCREASE", "HPA_MIN_REPLICAS"):
            moves.append(None)

        for i, old in enumerate(moves):
            targets = [w for w in range(len(model.workers)) if domain(w) and domain(w) not in used]
            x = Context(model, ch, d, st, targets)
            for k in CHECKS:
                if not k.when(ch):
                    continue
                r = k.run(x)
                checks.append({**r, "id": k.id, "name": k.name, "svc": ch["svc"]})
                if r["s"] != "pass":
                    return {"ok": False, "checks": checks, "steps": steps, "pods": st["pods"], "st": st}
            to = max(x.targets, key=lambda w: st["cpu"][w])
            used.add(domain(to))
            step = {"svc": ch["svc"], "to": to}
            if old:
                old.moved = True
                step["from"] = old.w
                _reserve(st, old.w, d, -1)
            elif st["quota"]:
                for key, v in (("pods", 1), ("cpu", d.cpu), ("mem", d.mem)):
                    if st["quota"][key] is not None:
                        st["quota"][key] -= v
            steps.append(step)
            st["pods"].append(Pod(f"{d.name}-new-{i + 1}", ch["svc"], 0, to, sim=True))
            _reserve(st, to, d, 1)
    return {"ok": True, "checks": checks, "steps": steps, "pods": st["pods"], "st": st}


def _reserve(st: dict, w: int, d, sign: int) -> None:
    for key, value in (("cpu", d.cpu), ("mem", d.mem), ("slots", 1)):
        if st[key][w] is not None:
            st[key][w] -= sign * value
    if not d.use:
        st["use"][w] = None
    elif st["use"][w]:
        for key in ("cpu", "mem"):
            st["use"][w][key] += sign * d.use[key]

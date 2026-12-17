"""Cluster changes paired with the leading Deployment placement on a copy."""

from collections.abc import Callable
from dataclasses import dataclass
from math import ceil

from extension_v2.engine.recommendation.feasibility import fail, ok, tolerated, unk
from extension_v2.engine.recommendation.model import Model, Worker

GIB = 1024
LADDER_ADD = ((2, 4), (4, 8), (8, 16))
"""Worker sizes tried (CPU cores, GiB)."""
LADDER_RESIZE = ((1, 2), (2, 4), (4, 8))


@dataclass(frozen=True)
class ClusterStrategy:
    id: str
    name: str
    note: str
    gen: Callable[[Model], list[dict]]


def _add_worker(m: Model) -> list[dict]:
    if not m.known():
        return []
    # Every node carries daemonsets and system pods: the lightest worker's other load stands for them (worst case).
    o = min((w.other for w in m.workers), key=lambda x: x["mem"])
    labels: dict = {}
    for s in m.services:
        for d in s.deploys:
            labels.update(d.selector or {})

    def variant(cpu: int, g: int) -> dict:
        def apply(c: Model) -> None:
            c.workers.append(Worker(
                name="new-worker", ready=True, zone=None, labels={**labels, "kubernetes.io/hostname": "new-worker"}, taints=[], pressure=[],
                cpu={"alloc": cpu * 1000, "req": o["cpu"]}, mem={"alloc": g * GIB, "req": o["mem"]},
                pods={"max": 110, "used": 0}, use={"cpu": o["useCpu"], "mem": o["useMem"]}, other=dict(o), added=f"New · {cpu} CPU · {g} GiB"))
        return {"size": f"{cpu} CPU · {g} GiB", "cpu": cpu, "g": g, "apply": apply}

    return [{"why": "More placement options", "label": lambda v: f"Add a worker · {v['size']}", "labels": labels,
             "checks": lambda c: [unk("can this cluster add a node: node pool / kind config not read")],
             "variants": [variant(c, g) for c, g in LADDER_ADD]}]


def _resize_worker(m: Model) -> list[dict]:
    return [_resize(w, wk) for w, wk in enumerate(m.workers) if wk.ready and wk.cpu and wk.mem]


def _resize(w: int, wk: Worker) -> dict:
    def variant(cpu: int, g: int) -> dict:
        def apply(c: Model) -> None:
            x = c.workers[w]
            x.cpu["alloc"] += cpu * 1000
            x.mem["alloc"] += g * GIB
            x.changed = f"Resized · +{cpu} CPU · +{g} GiB"
        return {"size": f"+{cpu} CPU · +{g} GiB", "cpu": cpu, "g": g, "apply": apply}

    return {"why": "More room for replicas",
             "label": lambda v: f"Resize {wk.name} · {v['size']}", "w": w,
             "checks": lambda c: [unk("resizing replaces the node: needs a drain and a window")],
             "variants": [variant(c, g) for c, g in LADDER_RESIZE]}


def _set_requests(m: Model) -> list[dict]:
    if not all(w.cpu and w.mem for w in m.workers):
        return []
    req, rows = m.required(), []
    for si, s in enumerate(m.services):
        if si not in req:
            continue
        for di, d in enumerate(s.deploys):
            if not d.use or d.cpu is None or d.mem is None:
                continue
            cpu, mem = max(d.cpu, ceil(d.use["cpu"] / 10) * 10), max(d.mem, ceil(d.use["mem"] / 32) * 32)
            if cpu > d.cpu or mem > d.mem:
                rows.append({"si": si, "di": di, "cpu": cpu, "mem": mem, "from": {"cpu": d.cpu, "mem": d.mem}})
    if not rows:
        return []
    names = ", ".join(m.services[x["si"]].name for x in rows)

    def checks(c: Model) -> list[dict]:
        add = {"cpu": 0.0, "mem": 0.0}
        for x in rows:
            k = sum(1 for p in m.pods if p.svc == x["si"] and p.dep == x["di"])
            add["cpu"] += k * (x["cpu"] - x["from"]["cpu"])
            add["mem"] += k * (x["mem"] - x["from"]["mem"])
        q = m.quota
        if q is None:
            quota = unk("quota not read")
        elif not q:
            quota = ok("no quota")
        elif (q["cpu"] is not None and q["cpu"] < add["cpu"]) or (q["mem"] is not None and q["mem"] < add["mem"]):
            quota = fail(f"needs +{add['cpu']:.0f}m · +{add['mem']:.0f}Mi of quota")
        else:
            quota = ok(f"+{add['cpu']:.0f}m · +{add['mem']:.0f}Mi of quota")
        tight = [w.name for w in c.workers if (w.cpu and w.cpu["req"] > w.cpu["alloc"]) or (w.mem and w.mem["req"] > w.mem["alloc"])]
        return [quota, fail(f"rollout: {', '.join(tight)} over its allocatable") if tight else ok("every pod still fits its worker")]

    def apply(c: Model) -> None:
        for x in rows:
            d = c.services[x["si"]].deploys[x["di"]]
            for p in c.pods:
                if p.svc == x["si"] and p.dep == x["di"]:
                    c.workers[p.w].cpu["req"] += x["cpu"] - x["from"]["cpu"]
                    c.workers[p.w].mem["req"] += x["mem"] - x["from"]["mem"]
            d.cpu, d.mem = x["cpu"], x["mem"]

    return [{"why": f"{names} use more than requested",
             "label": lambda v: f"Set requests · {names}", "list": rows, "touch": [x["si"] for x in rows], "checks": checks, "apply": apply}]


def _fix_node(m: Model) -> list[dict]:
    out = []
    for w, wk in enumerate(m.workers):
        if not wk.pressure:
            continue
        cond = wk.pressure[0]

        def apply(c: Model, w=w, cond=cond) -> None:
            c.workers[w].pressure = []
            c.workers[w].changed = f"{cond} fixed"
        out.append({"why": f"{wk.name} has {', '.join(wk.pressure)}: the scheduler places nothing there", "label": lambda v, wk=wk, cond=cond: f"Fix {cond} · {wk.name}",
                    "w": w, "checks": lambda c: [ok("node maintenance · no workload change")], "apply": apply})
    return out


def _lift_taint(m: Model) -> list[dict]:
    out = []
    for w, wk in enumerate(m.workers):
        if not wk.taints or not any(tolerated(wk, d) is False for s in m.services for d in s.deploys):
            continue

        def apply(c: Model, w=w) -> None:
            c.workers[w].taints = []
            c.workers[w].changed = "Taint removed"
        out.append({"why": f"{wk.taints[0]} keeps this app off {wk.name}", "label": lambda v, wk=wk: f"Untaint {wk.name}", "w": w,
                    "checks": lambda c, wk=wk: [unk(f"is {wk.name} reserved (GPU, licences)? not known")], "apply": apply})
    return out


CLUSTER = (
    ClusterStrategy("ADD_WORKER", "Add a worker", "additional placement target", _add_worker),
    ClusterStrategy("RESIZE_WORKER", "Resize a worker", "more room for replicas", _resize_worker),
    ClusterStrategy("SET_REQUESTS", "Set requests to use", "pods use more than they request", _set_requests),
    ClusterStrategy("FIX_NODE", "Fix a node condition", "a worker refuses new pods", _fix_node),
    ClusterStrategy("LIFT_TAINT", "Remove a taint", "a worker refuses this app", _lift_taint),

)

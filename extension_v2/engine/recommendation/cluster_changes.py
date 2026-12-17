"""Cluster changes: when the problem is room rather than placement, no Deployment change helps. These
change a copy of the cluster (capacity, node state, scheduling policy) and face the same failure sets of
today's workers. They are advice for whoever runs the cluster, never applied by this application.

Each generator reads today's results and returns proposals: why, a label, its own checks, an ``apply`` that
edits the copy, and for capacity a ladder of sizes that are all simulated.
"""

from collections.abc import Callable
from dataclasses import dataclass
from math import ceil

from extension_v2.engine.recommendation.feasibility import fail, ok, tolerated, unk
from extension_v2.engine.recommendation.model import Model, Worker

GIB = 1024
LADDER_ADD = ((2, 4), (4, 8), (8, 16))
"""Worker sizes tried (CPU cores, GiB)."""
LADDER_RESIZE = ((1, 2), (2, 4), (4, 8))


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def mb(v: float) -> str:
    return f"{v / GIB:.1f}".rstrip("0").rstrip(".") + " GiB" if v >= GIB else f"{round(v)}Mi"


def _fail_name(fail_set: list[int]) -> str:
    return " + ".join(f"N{n + 1}" for n in fail_set)


def is_short(r: dict) -> bool:
    fin = r["snaps"][-1]
    return r["short"]["cpu"] + r["short"]["mem"] > 1 or bool(fin["pending"]) or bool(fin["overloaded"])


def first_short(base: list[dict], workers: int) -> dict | None:
    """The first failure (fewest workers, then most short) that leaves work with no room while at least one
    of today's workers is still up: when every worker fails at once there is no room to add to."""
    short = [r for r in base if is_short(r) and len(r["fail"]) < workers]
    short.sort(key=lambda r: (len(r["fail"]), -(r["short"]["cpu"] + r["short"]["mem"])))
    return short[0] if short else None


def short_text(r: dict) -> str:
    fin = r["snaps"][-1]
    what = _plural(len(fin["pending"]), "pod") + " pending" if fin["pending"] else "other workloads pending"
    return f"{_fail_name(r['fail'])} down: {what}, short by {round(r['short']['cpu'])}m · {mb(r['short']['mem'])}"


@dataclass(frozen=True)
class ClusterStrategy:
    id: str
    name: str
    note: str
    gen: Callable[[Model, list[dict]], list[dict]]


def _add_worker(m: Model, base: list[dict]) -> list[dict]:
    r = first_short(base, len(m.workers))
    if not m.known() or r is None:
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
                name="new-worker", ready=True, zone=None, labels=dict(labels), taints=[], pressure=[],
                cpu={"alloc": cpu * 1000, "req": o["cpu"]}, mem={"alloc": g * GIB, "cap": g * GIB + 512, "req": o["mem"]},
                pods={"max": 110, "used": 0}, use={"cpu": o["useCpu"], "mem": o["useMem"]}, other=dict(o), added=f"New · {cpu} CPU · {g} GiB"))
        return {"size": f"{cpu} CPU · {g} GiB", "cpu": cpu, "g": g, "apply": apply}

    return [{"why": short_text(r), "label": lambda v: f"Add a worker · {v['size']}", "labels": labels,
             "checks": lambda c: [unk("can this cluster add a node: node pool / kind config not read")],
             "variants": [variant(c, g) for c, g in LADDER_ADD]}]


def _resize_worker(m: Model, base: list[dict]) -> list[dict]:
    if not m.known():
        return []
    n, peak = [0] * len(m.workers), [0.0] * len(m.workers)
    for r in (r for r in base if len(r["fail"]) == 1):
        fin = r["snaps"][-1]
        for w in fin["pressure"]:
            if not m.workers[w].pressure and w not in r["fail"]:
                n[w] += 1
                peak[w] = max(peak[w], *(s["mem"][w] or 0 for s in r["snaps"]))
    w = n.index(max(n))
    if not n[w]:
        return []
    wk = m.workers[w]

    def variant(cpu: int, g: int) -> dict:
        def apply(c: Model) -> None:
            x = c.workers[w]
            x.cpu["alloc"] += cpu * 1000
            x.mem["alloc"] += g * GIB
            x.mem["cap"] += g * GIB
            x.changed = f"Resized · +{cpu} CPU · +{g} GiB"
        return {"size": f"+{cpu} CPU · +{g} GiB", "cpu": cpu, "g": g, "apply": apply}

    return [{"why": f"{wk.name} reaches {round(100 * peak[w])}% memory when {_plural(n[w], 'other worker')} fails",
             "label": lambda v: f"Resize {wk.name} · {v['size']}", "w": w,
             "checks": lambda c: [unk("resizing replaces the node: needs a drain and a window")],
             "variants": [variant(c, g) for c, g in LADDER_RESIZE]}]


def _set_requests(m: Model, base: list[dict]) -> list[dict]:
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

    return [{"why": f"{names} use more than requested: evicted first under pressure, placed where they don't fit",
             "label": lambda v: f"Set requests · {names}", "list": rows, "touch": [x["si"] for x in rows], "checks": checks, "apply": apply}]


def _fix_node(m: Model, base: list[dict]) -> list[dict]:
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


def _lift_taint(m: Model, base: list[dict]) -> list[dict]:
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


def _priority(m: Model, base: list[dict]) -> list[dict]:
    weights = [w.weight for w in m.workflows if w.crit]
    if not weights or not m.known():
        return []
    top = max(weights)
    svcs = sorted({s for w in m.workflows if w.weight == top for s in w.req})
    crit = next(w.crit for w in m.workflows if w.weight == top)

    def apply(c: Model) -> None:
        c.priority = list(svcs)
    return [{"why": f"{', '.join(m.services[s].name for s in svcs)} serve {crit} workflows: today the kubelet may evict them before other workloads, and nothing preempts for them",
             "label": lambda v: f"Priority · {crit} services", "svcs": svcs, "touch": svcs,
             "checks": lambda c: [ok("cluster-scoped PriorityClass · needs cluster admin")], "apply": apply}]


CLUSTER = (
    ClusterStrategy("ADD_WORKER", "Add a worker", "work left with no room after a failure", _add_worker),
    ClusterStrategy("RESIZE_WORKER", "Resize a worker", "a survivor runs out of memory", _resize_worker),
    ClusterStrategy("SET_REQUESTS", "Set requests to use", "pods use more than they request", _set_requests),
    ClusterStrategy("FIX_NODE", "Fix a node condition", "a worker refuses new pods", _fix_node),
    ClusterStrategy("LIFT_TAINT", "Remove a taint", "a worker refuses this app", _lift_taint),
    ClusterStrategy("PRIORITY_CLASS", "Priority for critical services", "critical pods evicted like any other", _priority),
)

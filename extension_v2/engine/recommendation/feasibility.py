"""Feasibility Check: can the change be made, and where can its pod go. Each check is a plug-in that
answers pass, fail or unknown (``unk``: a fact was not read). A per-worker check narrows the workers the
new pod may go to; only confirmed targets can receive replicas.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from extension_v2.engine.recommendation.model import Model, Worker, Workload


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def ok(note: str) -> dict:
    return {"s": "pass", "note": note}


def fail(note: str) -> dict:
    return {"s": "fail", "note": note}


def unk(note: str) -> dict:
    return {"s": "unk", "note": note}


def tolerated(wk: Worker, d: Workload) -> bool | None:
    if wk.taints is None or d.tolerations is None:
        return None
    if "*" in d.tolerations:
        return True
    keys = {t.split("=")[0].split(":")[0] for t in d.tolerations}
    return all(("NoSchedule" not in t and "NoExecute" not in t) or t.split("=")[0].split(":")[0] in keys for t in wk.taints)


def selects(wk: Worker, d: Workload) -> bool | None:
    if d.selector is None:
        return None
    if not d.selector:
        return True
    return None if wk.labels is None else all(wk.labels.get(x) == v for x, v in d.selector.items())


@dataclass
class Context:
    model: Model
    ch: dict
    d: Workload
    st: dict
    """The copy's state: free ``cpu``, ``mem``, ``slots`` per worker, ``quota`` left."""
    targets: list[int] = field(default_factory=list)
    """Workers the new pod may still go to."""


def per_worker(x: Context, test: Callable[[int], bool | None], label: str) -> dict:
    out, unknown, keep = [], [], []
    for w in x.targets:
        r = test(w)
        if r is None:
            unknown.append(w)
        elif r:
            keep.append(w)
        else:
            out.append(w)
    x.targets = keep
    name = lambda w: x.model.workers[w].name  # noqa: E731
    if not keep:
        return unk("not read") if unknown else fail(f"no worker left · {label}")
    msg = f"{', '.join(map(name, out))} excluded" if out else f"{_plural(len(keep), 'worker')} fit"
    return ok(f"{msg} · {', '.join(map(name, unknown))} not read" if unknown else msg)


def _hpa(x: Context) -> dict:
    h = x.d.hpa
    if h is None:
        return unk("HPA not read · needs read permission")
    if not h:
        return ok("none")
    if x.ch["kind"] == "HPA_MIN_REPLICAS":
        return ok(f"min {h['min']} → {h['min'] + 1} of max {h['max']}") if h["max"] is None or h["min"] + 1 <= h["max"] else fail(f"max {h['max']} reached")
    if x.ch["kind"] == "REPLICA_INCREASE":
        return fail("HPA owns replicas")
    return ok(f"HPA {h['min']}–{h['max']} keeps the spread rule")


def _requests(x: Context) -> dict:
    d = x.d
    if d.cpu is None or d.mem is None:
        return unk("requests not read")
    if not d.cpu and not d.mem:
        return ok("none set")
    return ok(f"{d.cpu:.0f}m · {d.mem:.0f}Mi requested")


def _quota(x: Context) -> dict:
    q, d = x.st["quota"], x.d
    if q is None:
        return unk("not read")
    if not q:
        return ok("none")
    if q["pods"] is not None and q["pods"] < 1:
        return fail("pod quota used up")
    if q["cpu"] is not None and d.cpu is not None and q["cpu"] < d.cpu:
        return fail(f"{q['cpu']:.0f}m CPU quota left")
    if q["mem"] is not None and d.mem is not None and q["mem"] < d.mem:
        return fail(f"{q['mem']:.0f}Mi memory quota left")
    return ok("fits the quota left")


def _pdb(x: Context) -> dict:
    b = x.d.pdb
    n = sum(1 for p in x.st["pods"] if p.svc == x.ch["svc"] and not p.moved)
    if b is None:
        return unk("PDB not read")
    if not b:
        return ok("none · moving one pod is allowed")
    return ok(f"{n - b['minAvailable']} disruption allowed") if n - b["minAvailable"] >= 1 else fail(f"minAvailable {b['minAvailable']} of {n}: no pod may move")


def _zones(x: Context) -> dict:
    z = {w.zone for w in x.model.workers if w.zone}
    return ok(f"{len(z)} zones") if len(z) >= 2 else fail("1 zone" if z else "none on any node")


def _selector(x: Context) -> dict:
    sel = x.d.selector
    if sel is None:
        return unk("required node affinity · not evaluated")
    if not sel:
        return ok("none")
    return per_worker(x, lambda w: selects(x.model.workers[w], x.d), f"no worker has {', '.join(f'{a}={b}' for a, b in sel.items())}")


def _free(key: str, need: Callable[[Context], float | None]) -> Callable[[Context], dict]:
    unit = "m" if key == "cpu" else "Mi"

    def check(x: Context) -> dict:
        value = need(x)
        if value is None:
            return unk("requests not read")
        return per_worker(x, lambda w: None if x.st[key][w] is None else x.st[key][w] >= value,
                          f"{value:.0f}{unit} does not fit")

    return check


def _always(ch: dict) -> bool:
    return True


@dataclass(frozen=True)
class Check:
    id: str
    name: str
    group: str
    when: Callable[[dict], bool]
    run: Callable[[Context], dict]


CHECKS = (
    Check("domains", "Distinct placement", "Placement", _always,
          lambda x: ok("unused domain") if x.targets else fail("no distinct worker or zone left")),
    Check("kind", "Workload kind", "Workload", _always,
          lambda x: ok("Deployment") if x.d.kind == "Deployment" else unk("not read") if x.d.kind is None else fail(f"{x.d.kind}: needs its own volume and identity per replica")),
    Check("storage", "Volumes", "Workload", _always,
          lambda x: unk("not read") if x.d.volume is None else ok("no volume" if x.d.volume == "none" else "volume can attach on any node") if x.d.volume in ("none", "pvc-rwx")
          else fail("local volume pins the pod to its node" if x.d.volume == "local-path" else "ReadWriteOnce volume attaches to one node")),
    Check("hpa", "Autoscaler", "Workload", _always, _hpa),
    Check("limits", "Requests", "Resources", _always, _requests),
    Check("ready", "Ready workers", "Placement", _always, lambda x: per_worker(x, lambda w: x.model.workers[w].ready, "none ready")),
    Check("pressure", "Node pressure", "Placement", _always,
          lambda x: per_worker(x, lambda w: None if x.model.workers[w].pressure is None else not x.model.workers[w].pressure, "every worker under pressure")),
    Check("taints", "Taints", "Placement", _always, lambda x: per_worker(x, lambda w: tolerated(x.model.workers[w], x.d), "every worker tainted")),
    Check("selector", "Node selector / affinity", "Placement", _always, _selector),
    Check("cpu", "CPU", "Resources", _always, _free("cpu", lambda x: x.d.cpu)),
    Check("mem", "Memory", "Resources", _always, _free("mem", lambda x: x.d.mem)),
    Check("maxpods", "Pod slots", "Resources", _always,
          lambda x: per_worker(x, lambda w: None if x.st["slots"][w] is None else x.st["slots"][w] >= 1, "max pods reached")),
    Check("quota", "Namespace quota", "Resources", lambda ch: ch["kind"] in ("REPLICA_INCREASE", "HPA_MIN_REPLICAS"), _quota),
    Check("pdb", "Disruption budget", "Workload", lambda ch: ch["kind"] in ("TOPOLOGY_SPREAD", "ZONE_SPREAD"), _pdb),
    Check("zones", "Zone labels", "Placement", lambda ch: ch["kind"] == "ZONE_SPREAD", _zones),
)

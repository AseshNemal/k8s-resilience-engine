"""Builds the stage 5 model from what was read: the resolved topology, every pod and node of the cluster,
metrics-server usage, autoscalers, disruption budgets, quotas and volume claims. A list that could not be
read arrives as ``None`` and every field that depends on it stays ``None``.
"""

from collections.abc import Sequence
from math import ceil, floor

from extension_v2.engine.recommendation.model import WEIGHT, Flow, Model, Pod, Service, Worker, Workload
from extension_v2.engine.topology.discovery import Topology
from extension_v2.engine.workflow_discovery.model import Workflow
from extension_v2.integrations.kubernetes import models as k

MI = 2**20
ENDED = ("Succeeded", "Failed")


def _milli(nano: int | None) -> float | None:
    return None if nano is None else nano / 1e6


def _mib(b: int | None) -> float | None:
    return None if b is None else b / MI


def _worker(node: k.Node, pods: Sequence[k.Pod], usage: dict[str, k.Usage] | None) -> Worker:
    on = [p for p in pods if p.node == node.name and p.phase not in ENDED]
    req_cpu = None if any(p.request_cpu is None for p in on) else sum(p.request_cpu for p in on)
    req_mem = None if any(p.request_memory is None for p in on) else sum(p.request_memory for p in on)
    u = usage.get(node.name) if usage is not None else None
    cpu = {"alloc": _milli(node.allocatable_cpu), "req": _milli(req_cpu)} if node.allocatable_cpu is not None and req_cpu is not None else None
    mem = ({"alloc": _mib(node.allocatable_memory), "req": _mib(req_mem)}
           if node.allocatable_memory is not None and req_mem is not None else None)
    return Worker(
        name=node.name, ready=node.ready, zone=node.zone, labels=dict(node.labels), taints=list(node.taints), pressure=list(node.pressure),
        cpu=cpu, mem=mem, pods={"max": node.allocatable_pods, "used": len(on)} if node.allocatable_pods is not None else None,
        use={"cpu": _milli(u.nano), "mem": _mib(u.bytes)} if u is not None and u.nano is not None and u.bytes is not None else None)


def _volume(pod: k.Pod, claims: dict[str, k.Claim] | None) -> str | None:
    if not pod.claims:
        return "none"
    if claims is None:
        return None
    kinds = []
    for name in pod.claims:
        c = claims.get(name)
        if c is None:
            return None
        if c.selected_node or c.storage_class == "local-path":
            kinds.append("local-path")
        elif "ReadWriteMany" in c.access_modes or "ReadOnlyMany" in c.access_modes:
            kinds.append("pvc-rwx")
        else:
            kinds.append("pvc-rwo")
    return next((x for x in ("local-path", "pvc-rwo") if x in kinds), "pvc-rwx")


def _budget(pod: k.Pod, replicas: int, pdbs: Sequence[k.DisruptionBudget] | None) -> dict | bool | None:
    if pdbs is None:
        return None
    for b in pdbs:
        if b.selector and all(pod.labels.get(x) == v for x, v in b.selector.items()):
            def count(v, up):
                if isinstance(v, str) and v.endswith("%"):
                    share = replicas * float(v[:-1]) / 100
                    return ceil(share) if up else floor(share)
                return int(v)
            if b.min_available is not None:
                return {"minAvailable": count(b.min_available, True)}
            if b.max_unavailable is not None:
                return {"minAvailable": replicas - count(b.max_unavailable, True)}
    return False


def build(topology: Topology, workers: Sequence[str], pods: Sequence[k.Pod], nodes: Sequence[k.Node], cluster_services: Sequence[k.Service],
          node_usage: Sequence[k.Usage] | None, pod_usage: Sequence[k.Usage] | None,
          autoscalers: Sequence[k.Autoscaler] | None, budgets: Sequence[k.DisruptionBudget] | None,
          quotas: Sequence[k.Quota] | None, claims: Sequence[k.Claim] | None, workflows: Sequence[Workflow]) -> Model:
    selectors = {s.name: dict(s.selector) for s in cluster_services if s.namespace == topology.namespace}
    by_node = {n.name: n for n in nodes}
    nu = {u.name: u for u in node_usage} if node_usage is not None else None
    pu = {u.name: u for u in pod_usage} if pod_usage is not None else None
    raw = {p.name: p for p in pods if p.namespace == topology.namespace}
    cl = {c.name: c for c in claims} if claims is not None else None
    model_workers = [_worker(by_node[n], pods, nu) for n in workers]
    wi = {n: i for i, n in enumerate(workers)}

    services, app_pods = [], []
    for placement in topology.services:
        groups: dict[str, list] = {}
        for p in placement.pods:
            if p.ready and p.node in wi and p.workload and p.name in raw:
                groups.setdefault(p.workload, []).append(p)
        if not groups:
            continue
        si, deploys = len(services), []
        for di, (workload, placed) in enumerate(sorted(groups.items())):
            kind, name = workload.split("/", 1)
            first = raw[placed[0].name]
            used = [pu.get(p.name) for p in placed] if pu is not None else []
            used = [u for u in used if u is not None and u.nano is not None and u.bytes is not None]
            hpa = None if autoscalers is None else next(({"min": a.min_replicas, "max": a.max_replicas} for a in autoscalers if a.target == workload), False)
            deploys.append(Workload(
                name=name, label=placement.service, kind=kind, cpu=_milli(first.request_cpu), mem=_mib(first.request_memory), qos=first.qos,
                use={"cpu": sum(u.nano for u in used) / len(used) / 1e6, "mem": sum(u.bytes for u in used) / len(used) / MI} if used else None,
                volume=_volume(first, cl), hpa=hpa, pdb=_budget(first, len(placed), budgets),
                selector=None if first.required_affinity else dict(first.node_selector), tolerations=list(first.tolerations),
                match_labels=selectors[placement.service]))
            app_pods += [Pod(p.name, si, di, wi[p.node]) for p in sorted(placed, key=lambda p: p.name)]
        services.append(Service(placement.service, deploys))

    # The added-worker ladder uses the lightest background load.
    for i, w in enumerate(model_workers):
        if not (w.cpu and w.mem and w.use):
            continue
        mine = [services[p.svc].deploys[p.dep] for p in app_pods if p.w == i]
        if any(d.cpu is None or d.mem is None or not d.use for d in mine):
            continue
        total = lambda f: sum(f(d) for d in mine)  # noqa: E731
        w.other = {"cpu": max(0.0, w.cpu["req"] - total(lambda d: d.cpu)), "mem": max(0.0, w.mem["req"] - total(lambda d: d.mem)),
                   "useCpu": max(0.0, w.use["cpu"] - total(lambda d: d.use and d.use["cpu"])),
                   "useMem": max(0.0, w.use["mem"] - total(lambda d: d.use and d.use["mem"]))}

    ix = {s.name: i for i, s in enumerate(services)}
    flows = []
    for wf in workflows:
        req = [s.service for s in wf.services if s.role == "required"]
        if not all(n in ix for n in req):
            continue  # a workflow that cannot work today is not assessed, as in stage 4
        crit = getattr(wf, "criticality", None)
        flows.append(Flow(wf.name, wf.source, crit, WEIGHT.get(crit, 1), [ix[n] for n in req],
                          [ix[s.service] for s in wf.services if s.role != "required" and s.service in ix]))

    quota: dict | bool | None = None
    if quotas is not None:
        quota = False
        if quotas:
            left: dict = {"pods": None, "cpu": None, "mem": None}
            for q in quotas:
                for key, name, scale in (("pods", "pods", 1), ("cpu", "cpu", 1e6), ("memory", "mem", MI)):
                    if key in q.left:
                        v = q.left[key] / scale
                        left[name] = v if left[name] is None else min(left[name], v)
            quota = left
    return Model(topology.namespace, model_workers, services, app_pods, flows, quota)

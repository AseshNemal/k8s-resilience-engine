"""Candidate Generation: one Deployment change for each required Service whose placement is a single
point of failure. A change type is a plug-in: the first whose condition matches is used, and one that is
switched off is skipped.

Limitation: the cluster does not say whether a Service still works as two copies; one that keeps its data in
memory does not. Services the user marked as single copy get no second one.
"""

from dataclasses import dataclass

from app.engine.recommendation.model import Model


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


@dataclass(frozen=True)
class Strategy:
    id: str
    name: str
    note: str


ADDS_COPY = ("REPLICA_INCREASE", "HPA_MIN_REPLICAS")
STRATEGIES = (
    Strategy("REPLICA_INCREASE", "+1 replica, spread", "single pod, no autoscaler"),
    Strategy("HPA_MIN_REPLICAS", "Raise HPA minimum", "single pod owned by an HPA"),
    Strategy("TOPOLOGY_SPREAD", "Spread replicas", "replicas crowded on one worker"),
    Strategy("ZONE_SPREAD", "Spread across zones", "spread on workers, not zones"),
)


def _match(sid: str, d, pods: list, nodes: set) -> str | None:
    """The reason the change applies, or None."""
    if sid == "REPLICA_INCREASE" and len(pods) == 1 and not d.hpa:
        return "single point · 1 ready pod"
    if sid == "HPA_MIN_REPLICAS" and len(pods) == 1 and d.hpa and d.hpa["min"] < 2:
        return f"HPA min {d.hpa['min']} · 1 ready pod"
    if sid == "TOPOLOGY_SPREAD" and len(pods) > 1 and len(nodes) < len(pods):
        return f"{len(pods)} pods on {_plural(len(nodes), 'worker')}"
    if sid == "ZONE_SPREAD" and len(nodes) > 1 and len(nodes) == len(pods):
        return f"spread over {len(nodes)} workers, not zones"
    return None


def generate(model: Model, off: frozenset[str], single: frozenset[str] = frozenset()) -> list[dict]:
    """``single``: names of the Services that work only as one copy."""
    required, out = model.required(), []
    for si, s in enumerate(model.services):
        if si not in required or len(s.deploys) != 1:
            continue
        pods = [p for p in model.pods if p.svc == si]
        nodes = {p.w for p in pods}
        for st in STRATEGIES:
            if st.id in off or st.id in ADDS_COPY and s.name in single:
                continue
            why = _match(st.id, s.deploys[0], pods, nodes)
            if why:
                zone = st.id == "ZONE_SPREAD"
                if zone and len({model.workers[w].zone for w in nodes if model.workers[w].zone}) == len(pods):
                    continue
                rule = {"topologyKey": "topology.kubernetes.io/zone" if zone else "kubernetes.io/hostname",
                        "maxSkew": 1, "minDomains": max(2, len(pods)), "whenUnsatisfiable": "DoNotSchedule",
                        "labelSelector": {"matchLabels": s.deploys[0].match_labels}}
                out.append({"kind": st.id, "svc": si, "why": why, "topologySpreadConstraints": [rule]})
                break
    return out

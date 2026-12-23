"""Selector-Based Service Resolution: Service → Pod → ReplicaSet → Deployment → Node for one application.

Input: the Services, pods, ReplicaSets, Deployments and nodes read from the cluster. Output: for each
Service with a selector, the pods whose labels contain every selector pair, each with its workload (from
controller owner references) and node. A pod owned by something other than a Deployment's ReplicaSet keeps
the owner's kind and name; a pod without an owner has none. Nothing unresolved is guessed: it is named in
``unresolved``.

Limitation: a Service's endpoints are not read, so a pod that matches the selector but is excluded from
the endpoints (for example by a readiness gate) still counts as selected.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from extension_v2.integrations.kubernetes.models import Deployment, Node, Pod, ReplicaSet, Service


@dataclass(frozen=True)
class PlacedPod:
    name: str
    node: str | None
    ready: bool
    phase: str | None
    workload: str | None
    """``Deployment/<name>``, or ``<Kind>/<name>`` of another controller; ``None`` without an owner."""


@dataclass(frozen=True)
class ServicePlacement:
    service: str
    pods: tuple[PlacedPod, ...]


@dataclass(frozen=True)
class Topology:
    namespace: str
    services: tuple[ServicePlacement, ...]
    nodes: tuple[Node, ...]
    """Every node of the cluster, the control plane included and marked."""
    unresolved: tuple[str, ...]


def _selects(service: Service, pod: Pod) -> bool:
    return bool(service.selector) and all(pod.labels.get(k) == v for k, v in service.selector.items())


def _workload(pod: Pod, replicasets: dict[str, ReplicaSet], deployments: dict[str, Deployment]) -> str | None:
    owner = pod.owner
    if owner is None:
        return None
    if owner.kind == "ReplicaSet" and owner.uid in replicasets:
        parent = replicasets[owner.uid].owner
        if parent is not None and parent.kind == "Deployment" and parent.uid in deployments:
            return f"Deployment/{deployments[parent.uid].name}"
    return f"{owner.kind}/{owner.name}"


def resolve(
    namespace: str,
    services: Sequence[Service],
    pods: Sequence[Pod],
    replicasets: Sequence[ReplicaSet],
    deployments: Sequence[Deployment],
    nodes: Sequence[Node],
) -> Topology:
    """Objects of other namespaces are ignored, so the lists may hold the whole cluster."""
    pods = [p for p in pods if p.namespace == namespace]
    by_rs = {r.uid: r for r in replicasets if r.namespace == namespace}
    by_deployment = {d.uid: d for d in deployments if d.namespace == namespace}
    unresolved: list[str] = []
    placements = []
    for service in sorted((s for s in services if s.namespace == namespace and s.selector), key=lambda s: s.name):
        placed = tuple(
            PlacedPod(p.name, p.node, p.ready, p.phase, _workload(p, by_rs, by_deployment))
            for p in sorted(pods, key=lambda p: p.name) if _selects(service, p)
        )
        if not placed:
            unresolved.append(f"Service {service.name} selects no pod")
        placements.append(ServicePlacement(service.name, placed))
    for pod in pods:
        if pod.owner is None:
            unresolved.append(f"pod {pod.name} has no owner")
        if pod.node is None:
            unresolved.append(f"pod {pod.name} is not scheduled on a node")
    return Topology(namespace, tuple(placements), tuple(sorted(nodes, key=lambda n: n.name)), tuple(unresolved))

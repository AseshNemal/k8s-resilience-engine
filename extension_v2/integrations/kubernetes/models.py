"""The Kubernetes objects the engine needs, reduced to the fields it uses.

A field the API did not report stays ``None``; it is never filled with a default.
"""

from dataclasses import dataclass, field

CONTROL_PLANE_LABELS = ("node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master")
ZONE_LABEL = "topology.kubernetes.io/zone"


@dataclass(frozen=True)
class OwnerRef:
    kind: str
    name: str
    uid: str


@dataclass(frozen=True)
class Node:
    name: str
    ready: bool | None
    control_plane: bool
    zone: str | None
    labels: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Pod:
    namespace: str
    name: str
    node: str | None
    """``None`` while the pod is not scheduled."""
    phase: str | None
    ready: bool
    labels: dict[str, str] = field(default_factory=dict)
    owner: OwnerRef | None = None


@dataclass(frozen=True)
class ReplicaSet:
    namespace: str
    name: str
    uid: str
    owner: OwnerRef | None = None


@dataclass(frozen=True)
class Deployment:
    namespace: str
    name: str
    uid: str
    replicas: int
    selector: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Service:
    namespace: str
    name: str
    selector: dict[str, str] = field(default_factory=dict)
    """Empty for a Service without a selector, which selects no pods."""


def _meta(item: dict) -> dict:
    return item.get("metadata") or {}


def _controller(item: dict) -> OwnerRef | None:
    for ref in _meta(item).get("ownerReferences") or []:
        if ref.get("controller"):
            return OwnerRef(kind=ref.get("kind", ""), name=ref.get("name", ""), uid=ref.get("uid", ""))
    return None


def node_from_api(item: dict) -> Node:
    labels = _meta(item).get("labels") or {}
    conditions = (item.get("status") or {}).get("conditions") or []
    ready = next((c.get("status") == "True" for c in conditions if c.get("type") == "Ready"), None)
    return Node(
        name=_meta(item).get("name", ""),
        ready=ready,
        control_plane=any(label in labels for label in CONTROL_PLANE_LABELS),
        zone=labels.get(ZONE_LABEL),
        labels=dict(labels),
    )


def pod_from_api(item: dict) -> Pod:
    meta, status = _meta(item), item.get("status") or {}
    ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions") or [])
    return Pod(
        namespace=meta.get("namespace", ""),
        name=meta.get("name", ""),
        node=(item.get("spec") or {}).get("nodeName") or None,
        phase=status.get("phase"),
        ready=ready and meta.get("deletionTimestamp") is None,
        labels=dict(meta.get("labels") or {}),
        owner=_controller(item),
    )


def replicaset_from_api(item: dict) -> ReplicaSet:
    meta = _meta(item)
    return ReplicaSet(
        namespace=meta.get("namespace", ""), name=meta.get("name", ""), uid=meta.get("uid", ""), owner=_controller(item)
    )


def deployment_from_api(item: dict) -> Deployment:
    meta, spec = _meta(item), item.get("spec") or {}
    return Deployment(
        namespace=meta.get("namespace", ""),
        name=meta.get("name", ""),
        uid=meta.get("uid", ""),
        # The API server defaults an omitted replica count to 1, so a stored object always carries one.
        replicas=spec.get("replicas", 1),
        selector=dict((spec.get("selector") or {}).get("matchLabels") or {}),
    )


def service_from_api(item: dict) -> Service:
    meta = _meta(item)
    return Service(
        namespace=meta.get("namespace", ""),
        name=meta.get("name", ""),
        selector=dict((item.get("spec") or {}).get("selector") or {}),
    )

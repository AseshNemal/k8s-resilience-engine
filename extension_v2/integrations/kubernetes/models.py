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
    allocatable_cpu: int | None = None
    """Nanocores the scheduler may place pods into."""
    allocatable_memory: int | None = None
    """Bytes."""
    capacity_memory: int | None = None
    allocatable_pods: int | None = None
    taints: tuple[str, ...] = ()
    """``key=value:Effect``."""
    pressure: tuple[str, ...] = ()
    """Conditions that are True among MemoryPressure, DiskPressure and PIDPressure."""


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
    request_cpu: int | None = None
    """Nanocores the scheduler reserves: the containers' requests summed, or the largest init container's if more.
    Admission has already written LimitRange defaults into the spec. A container without a request counts 0."""
    request_memory: int | None = None
    qos: str | None = None
    """``status.qosClass``: BestEffort, Burstable or Guaranteed."""
    tolerations: tuple[str, ...] = ()
    """``key`` or ``key=value:Effect``; ``*`` tolerates every taint."""
    node_selector: dict[str, str] = field(default_factory=dict)
    required_affinity: bool = False
    """A required node affinity is set: which nodes it allows is not evaluated."""
    claims: tuple[str, ...] = ()
    """PersistentVolumeClaim names the pod mounts."""
    uid: str = ""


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
    ports: tuple[int, ...] = ()
    """Its TCP ports, for sending test requests through the API server's Service proxy."""


def _meta(item: dict) -> dict:
    return item.get("metadata") or {}


def _controller(item: dict) -> OwnerRef | None:
    for ref in _meta(item).get("ownerReferences") or []:
        if ref.get("controller"):
            return OwnerRef(kind=ref.get("kind", ""), name=ref.get("name", ""), uid=ref.get("uid", ""))
    return None


PRESSURE = ("MemoryPressure", "DiskPressure", "PIDPressure")


def _taint(t: dict) -> str:
    value = f"={t['value']}" if t.get("value") else ""
    return f"{t.get('key', '')}{value}:{t.get('effect', '')}"


def node_from_api(item: dict) -> Node:
    labels = _meta(item).get("labels") or {}
    status = item.get("status") or {}
    conditions = status.get("conditions") or []
    ready = next((c.get("status") == "True" for c in conditions if c.get("type") == "Ready"), None)
    alloc, cap = status.get("allocatable") or {}, status.get("capacity") or {}
    pods = _quantity(alloc.get("pods"), False)
    return Node(
        name=_meta(item).get("name", ""),
        ready=ready,
        control_plane=any(label in labels for label in CONTROL_PLANE_LABELS),
        zone=labels.get(ZONE_LABEL),
        labels=dict(labels),
        allocatable_cpu=_quantity(alloc.get("cpu"), True),
        allocatable_memory=_quantity(alloc.get("memory"), False),
        capacity_memory=_quantity(cap.get("memory"), False),
        allocatable_pods=pods,
        taints=tuple(_taint(t) for t in (item.get("spec") or {}).get("taints") or []),
        pressure=tuple(c.get("type") for c in conditions if c.get("type") in PRESSURE and c.get("status") == "True"),
    )


def _requests(spec: dict) -> tuple[int | None, int | None]:
    def total(containers: list, key: str, cpu: bool) -> int | None:
        values = [_quantity(((c.get("resources") or {}).get("requests") or {}).get(key, "0"), cpu) for c in containers]
        return None if None in values else sum(values)
    out = []
    for key, cpu in (("cpu", True), ("memory", False)):
        main = total(spec.get("containers") or [], key, cpu)
        init = [total([c], key, cpu) for c in spec.get("initContainers") or []]
        out.append(None if main is None or None in init else max([main, *init]))
    return out[0], out[1]


def _toleration(t: dict) -> str:
    if t.get("operator") == "Exists" and not t.get("key"):
        return "*"
    value = f"={t['value']}" if t.get("value") else ""
    return f"{t.get('key', '')}{value}:{t['effect']}" if t.get("effect") else t.get("key", "")


def pod_from_api(item: dict) -> Pod:
    meta, status, spec = _meta(item), item.get("status") or {}, item.get("spec") or {}
    ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions") or [])
    cpu, memory = _requests(spec)
    affinity = ((spec.get("affinity") or {}).get("nodeAffinity") or {}).get("requiredDuringSchedulingIgnoredDuringExecution")
    return Pod(
        namespace=meta.get("namespace", ""),
        name=meta.get("name", ""),
        node=(item.get("spec") or {}).get("nodeName") or None,
        phase=status.get("phase"),
        ready=ready and meta.get("deletionTimestamp") is None,
        labels=dict(meta.get("labels") or {}),
        owner=_controller(item),
        request_cpu=cpu,
        request_memory=memory,
        qos=status.get("qosClass"),
        tolerations=tuple(_toleration(t) for t in spec.get("tolerations") or []),
        node_selector=dict(spec.get("nodeSelector") or {}),
        required_affinity=bool(affinity),
        claims=tuple(v["persistentVolumeClaim"]["claimName"] for v in spec.get("volumes") or []
                     if (v.get("persistentVolumeClaim") or {}).get("claimName")),
        uid=meta.get("uid", ""),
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
        ports=tuple(int(p["port"]) for p in (item.get("spec") or {}).get("ports") or []
                    if isinstance(p, dict) and isinstance(p.get("port"), int) and p.get("protocol", "TCP") == "TCP"),
    )


@dataclass(frozen=True)
class Usage:
    """CPU in nanocores and memory working set in bytes, as metrics-server measured them at ``time``.
    ``None`` when the value is missing or not a quantity this parser knows: unknown, never zero."""
    name: str
    nano: int | None
    bytes: int | None
    time: str | None


_SCALE = {"n": 1, "u": 10**3, "m": 10**6, "": 10**9, "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40,
          "k": 10**3, "M": 10**6, "G": 10**9, "T": 10**12}


def _quantity(text: object, cpu: bool) -> int | None:
    """A Kubernetes quantity: CPU in nanocores, memory in bytes."""
    if not isinstance(text, str):
        return None
    number = text.rstrip("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
    suffix = text[len(number):]
    if suffix not in _SCALE:
        return None
    try:
        value = float(number)
    except ValueError:
        return None
    # A plain CPU number is cores; a plain memory number is bytes.
    scale = _SCALE[suffix] if suffix or cpu else 1
    return round(value * scale)


def node_usage_from_api(item: dict) -> Usage:
    usage = item.get("usage") or {}
    return Usage(_meta(item).get("name", ""), _quantity(usage.get("cpu"), True), _quantity(usage.get("memory"), False),
                 item.get("timestamp"))


def pod_usage_from_api(item: dict) -> Usage:
    """A pod's usage is the sum of its containers'; one unreadable container makes the sum unknown."""
    containers = item.get("containers") or []
    cpu = [_quantity((c.get("usage") or {}).get("cpu"), True) for c in containers]
    memory = [_quantity((c.get("usage") or {}).get("memory"), False) for c in containers]
    total = lambda values: sum(values) if values and None not in values else None  # noqa: E731
    return Usage(_meta(item).get("name", ""), total(cpu), total(memory), item.get("timestamp"))


@dataclass(frozen=True)
class Autoscaler:
    namespace: str
    name: str
    target: str
    """``<Kind>/<name>`` of the scaled workload."""
    min_replicas: int
    max_replicas: int | None


@dataclass(frozen=True)
class DisruptionBudget:
    namespace: str
    name: str
    selector: dict[str, str]
    min_available: int | str | None
    """A number or a percentage, as written."""
    max_unavailable: int | str | None


@dataclass(frozen=True)
class Quota:
    """What is left of a ResourceQuota: hard minus used, per resource it limits (CPU in nanocores, memory in
    bytes). A resource it does not limit is absent."""
    namespace: str
    name: str
    left: dict[str, int]


@dataclass(frozen=True)
class Claim:
    namespace: str
    name: str
    access_modes: tuple[str, ...]
    storage_class: str | None
    selected_node: str | None
    """Set when the volume was provisioned on one node (local storage)."""


def autoscaler_from_api(item: dict) -> Autoscaler:
    spec = item.get("spec") or {}
    ref = spec.get("scaleTargetRef") or {}
    return Autoscaler(_meta(item).get("namespace", ""), _meta(item).get("name", ""), f"{ref.get('kind', '')}/{ref.get('name', '')}",
                      spec.get("minReplicas", 1), spec.get("maxReplicas"))


def disruption_budget_from_api(item: dict) -> DisruptionBudget:
    spec = item.get("spec") or {}
    return DisruptionBudget(_meta(item).get("namespace", ""), _meta(item).get("name", ""),
                            dict((spec.get("selector") or {}).get("matchLabels") or {}), spec.get("minAvailable"), spec.get("maxUnavailable"))


QUOTA_KEYS = {"pods": ("pods", False), "requests.cpu": ("cpu", True), "cpu": ("cpu", True),
              "requests.memory": ("memory", False), "memory": ("memory", False)}


def quota_from_api(item: dict) -> Quota:
    status = item.get("status") or {}
    hard, used = status.get("hard") or {}, status.get("used") or {}
    left: dict[str, int] = {}
    for key, (name, cpu) in QUOTA_KEYS.items():
        h, u = _quantity(hard.get(key), cpu), _quantity(used.get(key, "0"), cpu)
        if h is not None and u is not None:
            left[name] = min(left.get(name, h - u), h - u)
    return Quota(_meta(item).get("namespace", ""), _meta(item).get("name", ""), left)


def claim_from_api(item: dict) -> Claim:
    meta, spec = _meta(item), item.get("spec") or {}
    return Claim(meta.get("namespace", ""), meta.get("name", ""), tuple(spec.get("accessModes") or ()), spec.get("storageClassName"),
                 (meta.get("annotations") or {}).get("volume.kubernetes.io/selected-node"))

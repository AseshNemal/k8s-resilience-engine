"""The cluster as stage 5 sees it: workers with their capacity, Services with their workloads, this
application's pods and the workflows, all by index.

``None`` means not read: it is reported as unknown and never replaced by a guess. CPU is in millicores and
memory in MiB. The objects are mutable because the What-if Copy and the cluster changes edit a deep copy;
the model read from the cluster is never changed.
"""

from dataclasses import dataclass, field

WEIGHT = {"High": 3, "Medium": 2, "Low": 1}
"""Workflow criticality weight; a workflow without one weighs 1."""


@dataclass
class Worker:
    name: str
    ready: bool | None
    zone: str | None
    labels: dict | None
    taints: list | None
    """``key=value:Effect``."""
    pressure: list | None
    """Node conditions that are True among MemoryPressure, DiskPressure and PIDPressure."""
    cpu: dict | None
    """``alloc`` and ``req``: allocatable and requested by every pod on the worker."""
    mem: dict | None
    """``alloc``, ``cap`` (capacity: past it the worker is overloaded) and ``req``."""
    pods: dict | None
    """``max`` and ``used`` pod slots."""
    use: dict | None
    """``cpu`` and ``mem`` measured by metrics-server."""
    other: dict | None = None
    """What the other workloads on the worker request (``cpu``, ``mem``) and use (``useCpu``, ``useMem``)."""
    added: str | None = None
    """Set on a worker a cluster change added."""
    changed: str | None = None
    """Set on a worker a cluster change altered."""


@dataclass
class Workload:
    name: str
    label: str
    """The Service it serves: used as the ``app`` label in patches."""
    kind: str | None
    cpu: float | None
    """Requested per pod."""
    mem: float | None
    qos: str | None
    use: dict | None
    """Measured per pod, averaged over its pods."""
    volume: str | None
    """``none``, ``pvc-rwx``, ``pvc-rwo`` or ``local-path`` (bound to one node)."""
    hpa: dict | bool | None
    """``{"min", "max"}``, False when none, None when not read."""
    pdb: dict | bool | None
    """``{"minAvailable"}``, False when none, None when not read."""
    selector: dict | None
    """Node selector; None when a required node affinity is set (not evaluated)."""
    tolerations: list | None


@dataclass
class Service:
    name: str
    deploys: list[Workload]


@dataclass
class Pod:
    name: str
    svc: int
    dep: int
    w: int
    moved: bool = False
    """Taken off its worker by a spread change on the copy."""
    sim: bool = False
    """Added on the copy."""


@dataclass
class Flow:
    name: str
    source: str
    crit: str | None
    weight: int
    req: list[int]
    opt: list[int]


@dataclass
class Model:
    app: str
    workers: list[Worker]
    services: list[Service]
    pods: list[Pod]
    workflows: list[Flow]
    quota: dict | bool | None
    """What is left: ``pods``, ``cpu``, ``mem`` (None = not limited); False without a quota; None when not read."""
    priority: list[int] = field(default_factory=list)
    """Services given a high priority class by a cluster change."""

    def required(self) -> set[int]:
        if self.workflows:
            return {s for w in self.workflows for s in w.req}
        return set(range(len(self.services)))

    def known(self) -> bool:
        """Capacity, requests and use are read for every worker: what cluster changes need."""
        return all(w.cpu and w.mem and w.use and w.other for w in self.workers)

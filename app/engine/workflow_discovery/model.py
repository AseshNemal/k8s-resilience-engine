"""What a workflow is: a named user action and the services it depends on.

A workflow belongs to one application (namespace) of one cluster, identified by its ``kube-system`` UID,
so a workflow saved on one cluster is never applied to another. ``source`` says where it came from:
``declared`` is a person's statement, never observed behaviour; ``observed`` comes from traces, and its
roles are Frequency Classification candidates, with the counts behind them in ``evidence``.

A declared workflow may also contain other workflows of the same application (``parts``), each required or
optional like a service; ``compose.py`` holds the rules for nesting and expanding them.
"""

from dataclasses import dataclass

ROLES = ("required", "optional")
"""required: the workflow fails when the service is down. optional: it still works, with less."""

SOURCES = ("declared", "observed")


@dataclass(frozen=True)
class WorkflowService:
    service: str
    role: str


@dataclass(frozen=True)
class WorkflowPart:
    """Another workflow this one contains, by id: editing it changes every workflow that contains it."""
    workflow_id: str
    role: str


@dataclass(frozen=True)
class Entry:
    """Where a user action enters the application, so the workflow can be tested: a Service, port and path."""
    service: str
    port: int
    path: str
    first: tuple[str, ...] = ()
    """Paths requested before it, in order, when the action needs them (a cart must be filled to check out)."""


@dataclass(frozen=True)
class Workflow:
    id: str
    name: str
    namespace: str
    cluster_uid: str
    services: tuple[WorkflowService, ...]
    source: str
    saved_at: str
    evidence: dict | None = None
    """For an observed workflow: entry service, operation, request count, the trace window and per-service
    counts, as they were when it was saved."""
    parts: tuple[WorkflowPart, ...] = ()
    entry: Entry | None = None
    part_only: bool = False
    """A step of the workflows that contain it, not a user action of its own: judged only through them, so a
    failure it causes counts once, against each workflow a user starts."""

    def to_dict(self) -> dict:
        return {
            "id": self.id, "name": self.name, "namespace": self.namespace, "clusterUid": self.cluster_uid,
            "services": [{"service": s.service, "role": s.role} for s in self.services],
            "source": self.source, "savedAt": self.saved_at, "evidence": self.evidence,
            "parts": [{"workflow": p.workflow_id, "role": p.role} for p in self.parts],
            "entry": {"service": self.entry.service, "port": self.entry.port, "path": self.entry.path,
                      "first": list(self.entry.first)} if self.entry else None,
            "partOnly": self.part_only,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Workflow":
        entry = data.get("entry")
        return cls(
            id=data["id"], name=data["name"], namespace=data["namespace"], cluster_uid=data["clusterUid"],
            services=tuple(WorkflowService(s["service"], s["role"]) for s in data["services"]),
            source=data["source"],
            saved_at=data.get("savedAt") or data["declaredAt"],  # files written before observed workflows existed
            evidence=data.get("evidence"),
            parts=tuple(WorkflowPart(p["workflow"], p["role"]) for p in data.get("parts") or ()),
            entry=Entry(entry["service"], int(entry["port"]), entry["path"], tuple(entry.get("first") or ())) if entry else None,
            part_only=bool(data.get("partOnly")),
        )

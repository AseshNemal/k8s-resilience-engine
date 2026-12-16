"""What a workflow is: a named user action and the services it depends on.

A workflow belongs to one application (namespace) of one cluster, identified by its ``kube-system`` UID,
so a workflow saved on one cluster is never applied to another. ``source`` says where it came from:
``declared`` is a person's statement, never observed behaviour; ``observed`` comes from traces, and its
roles are Frequency Classification candidates, with the counts behind them in ``evidence``.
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

    def to_dict(self) -> dict:
        return {
            "id": self.id, "name": self.name, "namespace": self.namespace, "clusterUid": self.cluster_uid,
            "services": [{"service": s.service, "role": s.role} for s in self.services],
            "source": self.source, "savedAt": self.saved_at, "evidence": self.evidence,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Workflow":
        return cls(
            id=data["id"], name=data["name"], namespace=data["namespace"], cluster_uid=data["clusterUid"],
            services=tuple(WorkflowService(s["service"], s["role"]) for s in data["services"]),
            source=data["source"],
            saved_at=data.get("savedAt") or data["declaredAt"],  # files written before observed workflows existed
            evidence=data.get("evidence"),
        )

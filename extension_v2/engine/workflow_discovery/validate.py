"""Turn a person's declaration into a workflow, checked against the services the cluster has now.

The form only offers real services, but the request is checked again here: nothing a client sends is
trusted. Every refusal carries a code and a message the page can show.
"""

import uuid
from collections.abc import Collection, Mapping

from extension_v2.engine.workflow_discovery.model import ROLES, Workflow, WorkflowService

MAX_NAME = 80


class WorkflowRefused(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def declare(
    name: str,
    namespace: str,
    services: list[tuple[str, str]],
    *,
    applications: Mapping[str, Collection[str]],
    existing: Collection[Workflow],
    cluster_uid: str,
    now: str,
) -> Workflow:
    """``applications`` maps each application namespace to its Service names, as read from the cluster."""
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME:
        raise WorkflowRefused("WORKFLOW_INVALID", f"give the workflow a name of 1 to {MAX_NAME} characters")
    if namespace not in applications:
        raise WorkflowRefused("WORKFLOW_UNKNOWN_APPLICATION", f"the cluster has no application in namespace {namespace!r}")
    if not services:
        raise WorkflowRefused("WORKFLOW_INVALID", "choose at least one service")
    names = [service for service, _ in services]
    if len(set(names)) != len(names):
        raise WorkflowRefused("WORKFLOW_INVALID", "each service may be chosen once")
    unknown = sorted(set(names) - set(applications[namespace]))
    if unknown:
        raise WorkflowRefused("WORKFLOW_UNKNOWN_SERVICE", f"{namespace} has no service named {', '.join(unknown)}")
    if any(role not in ROLES for _, role in services):
        raise WorkflowRefused("WORKFLOW_INVALID", "each service is either required or optional")
    if not any(role == "required" for _, role in services):
        raise WorkflowRefused("WORKFLOW_INVALID", "at least one service must be required")
    if any(w.cluster_uid == cluster_uid and w.namespace == namespace and w.name.casefold() == name.casefold() for w in existing):
        raise WorkflowRefused("WORKFLOW_DUPLICATE", f"{namespace} already has a workflow named {name!r}")
    return Workflow(
        id=uuid.uuid4().hex, name=name, namespace=namespace, cluster_uid=cluster_uid,
        services=tuple(WorkflowService(s, r) for s, r in services), source="declared", declared_at=now,
    )

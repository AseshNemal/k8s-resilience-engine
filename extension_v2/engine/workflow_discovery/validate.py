"""Turn a person's declaration, or a workflow observed in traces, into a workflow to save.

A declaration is checked against the services the cluster has now: the form only offers real services,
but nothing a client sends is trusted. An observed workflow is rebuilt from traces by the server, never
taken from the client. Every refusal carries a code and a message the page can show.
"""

import uuid
from collections.abc import Collection, Mapping

from extension_v2.engine.workflow_discovery.model import ROLES, Workflow, WorkflowService
from extension_v2.engine.workflow_discovery.service import ObservedWorkflow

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
    _refuse_duplicate(name, namespace, existing, cluster_uid)
    return Workflow(
        id=uuid.uuid4().hex, name=name, namespace=namespace, cluster_uid=cluster_uid,
        services=tuple(WorkflowService(s, r) for s, r in services), source="declared", saved_at=now,
    )


def adopt(
    observed: ObservedWorkflow,
    *,
    existing: Collection[Workflow],
    cluster_uid: str,
    now: str,
    lookback_seconds: int,
    required_share: float,
) -> Workflow:
    """Keep an observed workflow, named after its operation, with the evidence its roles rest on."""
    if not observed.enough:
        raise WorkflowRefused("WORKFLOW_TOO_FEW_REQUESTS",
                              f"only {observed.requests} requests were traced; send more traffic and look again")
    name = observed.operation if len(observed.operation) <= MAX_NAME else observed.operation[:MAX_NAME - 1] + "…"
    _refuse_duplicate(name, observed.namespace, existing, cluster_uid)
    return Workflow(
        id=uuid.uuid4().hex, name=name, namespace=observed.namespace, cluster_uid=cluster_uid,
        services=tuple(WorkflowService(s.service, s.evidence.role) for s in observed.services),
        source="observed", saved_at=now,
        evidence={
            "entryService": observed.entry_service, "operation": observed.operation, "requests": observed.requests,
            "lookbackSeconds": lookback_seconds, "requiredShare": required_share,
            "services": [{"service": s.service, "requests": s.evidence.requests, "errors": s.evidence.errors,
                          "failedWith": s.evidence.failed_with} for s in observed.services],
            "calls": [{"caller": c, "callee": e, "requests": n} for c, e, n in observed.calls],
            "unlinked": list(observed.unlinked),
        },
    )


def _refuse_duplicate(name: str, namespace: str, existing: Collection[Workflow], cluster_uid: str) -> None:
    if any(w.cluster_uid == cluster_uid and w.namespace == namespace and w.name.casefold() == name.casefold() for w in existing):
        raise WorkflowRefused("WORKFLOW_DUPLICATE", f"{namespace} already has a workflow named {name!r}")

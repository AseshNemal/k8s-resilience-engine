"""Turn a person's declaration, or a workflow observed in traces, into a workflow to save.

A declaration is checked against the services the cluster has now: the form only offers real services,
but nothing a client sends is trusted. An observed workflow is rebuilt from traces by the server, never
taken from the client. Every refusal carries a code and a message the page can show.
"""

import uuid
from collections.abc import Collection, Mapping
from dataclasses import replace

from app.engine.workflow_discovery.compose import CompositionError, expand
from app.engine.workflow_discovery.model import ROLES, Entry, Workflow, WorkflowPart, WorkflowService
from app.engine.workflow_discovery.service import ObservedWorkflow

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
    parts: list[tuple[str, str]] = (),
    entry: Entry | None = None,
    workflow_id: str | None = None,
    part_only: bool = False,
) -> Workflow:
    """``applications`` maps each application namespace to its Service names, as read from the cluster.

    ``parts`` are ``(workflow id, role)`` sub-workflows. With ``workflow_id`` the declared workflow of that id
    is revised in place: workflows that contain it see the change.
    """
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME:
        raise WorkflowRefused("WORKFLOW_INVALID", f"give the workflow a name of 1 to {MAX_NAME} characters")
    if namespace not in applications:
        raise WorkflowRefused("WORKFLOW_UNKNOWN_APPLICATION", f"the cluster has no application in namespace {namespace!r}")
    if not services and not parts:
        raise WorkflowRefused("WORKFLOW_INVALID", "add at least one service or sub-workflow")
    names = [service for service, _ in services]
    if len(set(names)) != len(names):
        raise WorkflowRefused("WORKFLOW_INVALID", "each service may be chosen once")
    unknown = sorted(set(names) - set(applications[namespace]))
    if unknown:
        raise WorkflowRefused("WORKFLOW_UNKNOWN_SERVICE", f"{namespace} has no service named {', '.join(unknown)}")
    if any(role not in ROLES for _, role in [*services, *parts]):
        raise WorkflowRefused("WORKFLOW_INVALID", "each service and sub-workflow is either required or optional")
    if not any(role == "required" for _, role in [*services, *parts]):
        raise WorkflowRefused("WORKFLOW_INVALID", "at least one service or sub-workflow must be required")
    others = [w for w in existing if w.id != workflow_id]
    if workflow_id is not None:
        old = next((w for w in existing if w.id == workflow_id and w.cluster_uid == cluster_uid), None)
        if old is None:
            raise WorkflowRefused("WORKFLOW_NOT_FOUND", "that workflow no longer exists")
        if old.source != "declared":
            raise WorkflowRefused("WORKFLOW_NOT_EDITABLE", "a workflow observed in traces keeps its evidence; declare a new one")
        if old.namespace != namespace:
            raise WorkflowRefused("WORKFLOW_INVALID", "a workflow stays in its application")
    ids = [part for part, _ in parts]
    if len(set(ids)) != len(ids):
        raise WorkflowRefused("WORKFLOW_INVALID", "each sub-workflow may be added once")
    siblings = {w.id: w for w in others if w.cluster_uid == cluster_uid and w.namespace == namespace}
    if workflow_id in ids:
        raise WorkflowRefused("WORKFLOW_LOOP", f"{name!r} cannot contain itself")
    if any(part not in siblings for part in ids):
        raise WorkflowRefused("WORKFLOW_PART_MISSING", f"a sub-workflow must be a saved workflow of {namespace}")
    _refuse_duplicate(name, namespace, others, cluster_uid)
    workflow = Workflow(
        id=workflow_id or uuid.uuid4().hex, name=name, namespace=namespace, cluster_uid=cluster_uid,
        services=tuple(WorkflowService(s, r) for s, r in services), source="declared", saved_at=now,
        parts=tuple(WorkflowPart(p, r) for p, r in parts), entry=entry, part_only=part_only,
    )
    # The change may loop or nest too deep through a workflow that contains this one: check them all.
    together = {**siblings, workflow.id: workflow}
    try:
        for each in together.values():
            expand(each, together)
    except CompositionError as error:
        raise WorkflowRefused(error.code, error.message) from None
    return workflow


def adopt(
    observed: ObservedWorkflow,
    *,
    existing: Collection[Workflow],
    cluster_uid: str,
    now: str,
    lookback_seconds: int,
    required_share: float,
    name: str | None = None,
    roles: Mapping[str, str] | None = None,
) -> Workflow:
    """Keep an observed workflow with the evidence its roles rest on.

    A person reviewing it may give it a name (else it is named after its operation) and change the role of
    any service the traces showed; they cannot add one the traces did not show. A changed role is kept
    beside the observed one, so the record says what the traces showed and what the person decided.
    """
    if not observed.enough:
        raise WorkflowRefused("WORKFLOW_TOO_FEW_REQUESTS",
                              f"only {observed.requests} requests were traced; send more traffic and look again")
    if name is not None:
        name = " ".join(name.split())
        if not name or len(name) > MAX_NAME:
            raise WorkflowRefused("WORKFLOW_INVALID", f"give the workflow a name of 1 to {MAX_NAME} characters")
    else:
        name = observed.operation if len(observed.operation) <= MAX_NAME else observed.operation[:MAX_NAME - 1] + "…"
    roles = dict(roles or {})
    seen = {s.service for s in observed.services}
    unknown = sorted(set(roles) - seen)
    if unknown:
        raise WorkflowRefused("WORKFLOW_UNKNOWN_SERVICE",
                              f"the traces of this workflow did not show {', '.join(unknown)}; declare it instead")
    if any(role not in ROLES for role in roles.values()):
        raise WorkflowRefused("WORKFLOW_INVALID", "each service is either required or optional")
    chosen = {s.service: roles.get(s.service, s.evidence.role) for s in observed.services}
    if "required" not in chosen.values():
        raise WorkflowRefused("WORKFLOW_INVALID", "at least one service must be required")
    _refuse_duplicate(name, observed.namespace, existing, cluster_uid)
    changed = [s.service for s in observed.services if chosen[s.service] != s.evidence.role]
    return Workflow(
        id=uuid.uuid4().hex, name=name, namespace=observed.namespace, cluster_uid=cluster_uid,
        services=tuple(WorkflowService(s.service, chosen[s.service]) for s in observed.services),
        source="observed", saved_at=now,
        evidence={
            "entryService": observed.entry_service, "operation": observed.operation, "requests": observed.requests,
            "lookbackSeconds": lookback_seconds, "requiredShare": required_share,
            "reviewed": bool(changed) or name != observed.operation,
            "changedRoles": changed,
            "services": [{"service": s.service, "requests": s.evidence.requests, "share": s.evidence.share,
                          "observedRole": s.evidence.role, "errors": s.evidence.errors,
                          "failedWith": s.evidence.failed_with} for s in observed.services],
            "calls": [{"caller": c, "callee": e, "requests": n} for c, e, n in observed.calls],
            "unlinked": list(observed.unlinked),
        },
    )


def with_roles(workflow: Workflow, roles: Mapping[str, str]) -> Workflow:
    """The workflow with the roles a person accepted; a Service it did not list is added. For an observed
    workflow the evidence keeps the observed role beside it."""
    if any(role not in ROLES for role in roles.values()):
        raise WorkflowRefused("WORKFLOW_INVALID", "each service is either required or optional")
    chosen = {s.service: s.role for s in workflow.services} | dict(roles)
    if not workflow.parts and "required" not in chosen.values():
        raise WorkflowRefused("WORKFLOW_INVALID", "at least one service must be required")
    evidence = workflow.evidence
    if evidence:
        observed = {s["service"]: s["observedRole"] for s in evidence.get("services", ())}
        evidence = {**evidence, "reviewed": True, "changedRoles": [s for s, role in chosen.items() if observed.get(s) != role]}
    return replace(workflow, services=tuple(WorkflowService(s, r) for s, r in chosen.items()), evidence=evidence)


def _refuse_duplicate(name: str, namespace: str, existing: Collection[Workflow], cluster_uid: str) -> None:
    if any(w.cluster_uid == cluster_uid and w.namespace == namespace and w.name.casefold() == name.casefold() for w in existing):
        raise WorkflowRefused("WORKFLOW_DUPLICATE", f"{namespace} already has a workflow named {name!r}")

"""Workflow Composition: a workflow made of services and of other workflows (sub-workflows).

A workflow fails when any required part fails and is reduced when an optional part fails, whether the part
is a service or a sub-workflow; a sub-workflow fails by the same rule, one level down. Expansion turns a
nested workflow into the flat list of services the prediction and recommendation steps already take: a
service is required for the top workflow exactly when some path to it is required at every level. That
gives the same fail / reduced answer as judging the nesting level by level, so those steps stay unchanged.

Nesting is bounded (``MAX_DEPTH``) and may not loop; a part must be a workflow of the same cluster and
application.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace

from extension_v2.engine.workflow_discovery.model import Workflow, WorkflowService

MAX_DEPTH = 4
"""Levels below the top workflow. Deeper nesting is refused rather than expanded."""


class CompositionError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ExpandedService:
    service: str
    role: str
    via: tuple[str, ...]
    """Names of the sub-workflows on the path that gives the role, outermost first; empty for a direct service."""


def _walk(workflow: Workflow, by_id: Mapping[str, Workflow], stack: tuple[str, ...]) -> dict[str, tuple[bool, tuple[str, ...]]]:
    """Service → (required for ``workflow``, the path of sub-workflow names behind that role)."""
    found: dict[str, tuple[bool, tuple[str, ...]]] = {}

    def keep(service: str, required: bool, via: tuple[str, ...]) -> None:
        known = found.get(service)
        if known is None or (required and not known[0]) or (required == known[0] and len(via) < len(known[1])):
            found[service] = (required, via)

    for s in workflow.services:
        keep(s.service, s.role == "required", ())
    for part in workflow.parts:
        if part.workflow_id in stack:
            raise CompositionError("WORKFLOW_LOOP", f"{workflow.name!r} would contain itself")
        if len(stack) > MAX_DEPTH:
            raise CompositionError("WORKFLOW_TOO_DEEP", f"sub-workflows may be nested at most {MAX_DEPTH} levels deep")
        child = by_id.get(part.workflow_id)
        if child is None:
            raise CompositionError("WORKFLOW_PART_MISSING", f"a sub-workflow of {workflow.name!r} no longer exists")
        for service, (required, via) in _walk(child, by_id, (*stack, child.id)).items():
            keep(service, required and part.role == "required", (child.name, *via))
    return found


def expand(workflow: Workflow, by_id: Mapping[str, Workflow]) -> tuple[ExpandedService, ...]:
    """Every service the workflow needs, through any sub-workflow, with the role it has for this workflow."""
    walked = _walk(workflow, by_id, (workflow.id,))
    return tuple(ExpandedService(s, "required" if r else "optional", via) for s, (r, via) in walked.items())


def flatten(workflow: Workflow, by_id: Mapping[str, Workflow]) -> Workflow:
    """The same workflow with its sub-workflows expanded into services, for the steps that judge services."""
    if not workflow.parts:
        return workflow
    services = tuple(WorkflowService(e.service, e.role) for e in expand(workflow, by_id))
    return replace(workflow, services=services, parts=())


def for_application(workflows: Collection[Workflow], cluster_uid: str, namespace: str) -> list[Workflow]:
    """The application's counted workflows, each with its sub-workflows expanded.

    A part-only workflow is a step of others, so it is judged only inside them; counting it again would
    make one failure look like several broken user actions in the blast radius.

    Saving and removing refuse anything that cannot be expanded, so this happens only if the saved file was
    changed by hand. Such a workflow is left out instead of judged on part of what it needs; the Workflows
    page names its problem.
    """
    here = [w for w in workflows if w.cluster_uid == cluster_uid and w.namespace == namespace]
    by_id = {w.id: w for w in here}
    expanded = []
    for w in here:
        if w.part_only:
            continue
        try:
            expanded.append(flatten(w, by_id))
        except CompositionError:
            continue
    return expanded


def used_by(workflow_id: str, workflows: Collection[Workflow]) -> list[Workflow]:
    """The workflows that contain ``workflow_id`` directly."""
    return [w for w in workflows if any(p.workflow_id == workflow_id for p in w.parts)]

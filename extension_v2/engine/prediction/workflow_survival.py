"""Workflow Survival: a workflow survives only while every required service survives.

A workflow that cannot work today (a required service with no ready replica, or missing from the cluster)
is not assessed: a node failure is never blamed for it. An optional service that goes down leaves the
workflow working, with less; it is reported as ``reduced``.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from extension_v2.engine.prediction.service_survival import ServiceOutcome
from extension_v2.engine.workflow_discovery.model import Workflow


@dataclass(frozen=True)
class WorkflowBasis:
    """What a workflow needs, checked once against the cluster before any failure."""
    workflow: Workflow
    required: tuple[str, ...]
    optional: tuple[str, ...]
    broken_today: tuple[str, ...]
    """Required services that have no ready replica, or that the cluster does not have."""

    @property
    def assessed(self) -> bool:
        return not self.broken_today


@dataclass(frozen=True)
class WorkflowOutcome:
    workflow_id: str
    survives: bool
    missing: tuple[str, ...]
    """Required services the failure took down."""
    reduced: tuple[str, ...]
    """Optional services the failure took down."""


def workflow_basis(workflow: Workflow, baseline: Sequence[ServiceOutcome]) -> WorkflowBasis:
    """``baseline`` is Service Survival with no node failed."""
    state = {o.service: o.state for o in baseline}
    required = tuple(s.service for s in workflow.services if s.role == "required")
    optional = tuple(s.service for s in workflow.services if s.role != "required")
    broken = tuple(s for s in required if state.get(s, "down-before") == "down-before")
    return WorkflowBasis(workflow, required, optional, broken)


def calculate_workflow_survival(basis: WorkflowBasis, services: Sequence[ServiceOutcome]) -> WorkflowOutcome:
    down = {o.service for o in services if o.state == "down"}
    missing = tuple(s for s in basis.required if s in down)
    return WorkflowOutcome(basis.workflow.id, not missing, missing, tuple(s for s in basis.optional if s in down))

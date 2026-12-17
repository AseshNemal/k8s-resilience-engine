"""Failure prediction for one application: the four algorithms run for every planned failure, in order.

Workers are the nodes that can fail under the application: every node that is not control plane, and a
control-plane node that runs the application's pods. Nothing here reads the cluster.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from time import perf_counter

from extension_v2.engine.prediction.blast_radius import calculate_blast_radius
from extension_v2.engine.prediction.node_failure_simulator import simulate_node_failure
from extension_v2.engine.prediction.scenarios import Plan, failure_sets, plan
from extension_v2.engine.prediction.service_survival import ServiceOutcome, calculate_service_survival
from extension_v2.engine.prediction.workflow_survival import (
    WorkflowBasis, WorkflowOutcome, calculate_workflow_survival, workflow_basis)
from extension_v2.engine.topology.discovery import Topology
from extension_v2.engine.workflow_discovery.model import Workflow

ALGORITHMS = ("Node-Failure Simulation", "Service Survival", "Workflow Survival", "Blast Radius")


@dataclass(frozen=True)
class Scenario:
    failed: tuple[str, ...]
    services: tuple[ServiceOutcome, ...]
    workflows: tuple[WorkflowOutcome, ...]
    """Assessed workflows only."""
    blast_radius: float | None


@dataclass(frozen=True)
class Prediction:
    workers: tuple[str, ...]
    baseline: tuple[ServiceOutcome, ...]
    workflows: tuple[WorkflowBasis, ...]
    plan: Plan
    scenarios: tuple[Scenario, ...]
    seconds: float
    """Time the scenarios took, without reading the cluster."""


def workers_of(topology: Topology) -> tuple[str, ...]:
    used = {p.node for s in topology.services for p in s.pods if p.node}
    return tuple(n.name for n in topology.nodes if not n.control_plane or n.name in used)


def predict(topology: Topology, workflows: Sequence[Workflow], budget: int,
            progress: Callable[[tuple[str, ...], int, int], None] | None = None) -> Prediction:
    """``progress(failed, n, total)`` is called as each failure set is checked."""
    workers = workers_of(topology)
    baseline = calculate_service_survival(simulate_node_failure(topology, ()))
    bases = tuple(workflow_basis(w, baseline) for w in workflows)
    assessed = [b for b in bases if b.assessed]
    p = plan(len(workers), budget)
    start = perf_counter()
    scenarios = []
    for n, failed in enumerate(failure_sets(workers, p), 1):
        if progress:
            progress(failed, n, p.total)
        services = calculate_service_survival(simulate_node_failure(topology, frozenset(failed)))
        outcomes = tuple(calculate_workflow_survival(b, services) for b in assessed)
        scenarios.append(Scenario(failed, services, outcomes, calculate_blast_radius(outcomes)))
    return Prediction(workers, baseline, bases, p, tuple(scenarios), perf_counter() - start)

"""The cross-layer failure portfolio of the CONNECTED cluster's application.

Same artifacts as the disposable research portfolio (workflows, deployment, cross-layer graphs, per-node results and
the Component 4 hand-off), but every input is read from the cluster in one read through Member 3's
``load_application_snapshot``: the topology is Member 2's live discovery and the workflows are the ones reviewed
for this cluster (``workflow_basis``). Nothing is invented. With no reviewed workflow there is nothing to evaluate,
and the answer says so (``NO_REVIEWED_WORKFLOW``) instead of supplying assumed ones.

The failures are virtual: Member 3's evaluators run on a copy of the observed topology and the cluster is never changed.
"""

from collections.abc import Sequence
from datetime import datetime, timezone

from app.engine.failure_impact_prediction.cross_layer_graph import build_cross_layer_graph
from app.engine.failure_impact_prediction.portfolio_impact import predict_portfolio_failure_impact
from app.engine.failure_impact_prediction.service import (
    build_portfolio_failure_impact_report,
    load_application_snapshot,
    predict_failure_impact,
)
from app.shared.evidence_errors import EvidenceError
from app.shared.schemas.deployment import DeploymentGraph
from app.shared.schemas.workflow import WorkflowGraph
from experiments.failure_impact_validation.run_disposable_portfolio_demo import (
    COMPONENT4_HANDOFF_FILE,
    CROSS_LAYER_FILE,
    DEPLOYMENT_FILE,
    METADATA_FILE,
    RESULT_FILE,
    WORKFLOWS_FILE,
    _cross_layer_graph_export,
    _selected_nodes,
    _timestamp,
)

EVIDENCE_STATUS = "LIVE_CLUSTER_TOPOLOGY_VIRTUAL_FAILURE"
DISCLAIMER = (
    "Workflows are the ones reviewed for this cluster; placement is read from the connected cluster. "
    "Node failures are simulated on a copy of that placement: a prediction, not an observation. No cluster resource is changed."
)


def _live_inputs(namespace: str | None) -> tuple[tuple[WorkflowGraph, ...], DeploymentGraph, dict]:
    """One cluster read: the reviewed workflows and the observed topology they are evaluated on."""
    snapshot = load_application_snapshot(namespace)
    public = snapshot.public
    if public.get("state") != "ready":
        names = public.get("namespaces") or []
        if public.get("state") == "choose-application":
            raise EvidenceError("APPLICATION_CHOICE_REQUIRED",
                                "Several namespaces hold applications; choose one: " + ", ".join(names) + ".",
                                http_status=409, component="failure_impact")
        raise EvidenceError("NO_APPLICATION", "The connected cluster holds no application to assess.",
                            http_status=409, component="failure_impact")
    incomplete = set(public["topology"]["incompleteServices"])
    deployment = snapshot.discovery.graph.model_copy(deep=True)
    deployment.services = [service for service in deployment.services if service.name not in incomplete]
    workflows = tuple(workflow.model_copy(deep=True) for workflow in snapshot.evaluated_workflows)
    if not workflows:
        raise EvidenceError(
            "NO_REVIEWED_WORKFLOW",
            "No workflow has been reviewed for this application on this cluster, so there is no portfolio to evaluate. "
            "Review a workflow on the Workflows page; none is assumed.",
            http_status=409, component="failure_impact",
        )
    return workflows, deployment, public


def _base(public: dict, deployment: DeploymentGraph, generated_at: datetime) -> dict:
    return {
        "evidenceStatus": EVIDENCE_STATUS,
        "disclaimer": DISCLAIMER,
        "namespace": public["namespace"],
        "clusterFingerprint": public["cluster"]["fingerprint"],
        "capturedAt": public["capturedAt"],
        "generatedAt": _timestamp(generated_at),
        "deploymentSnapshotId": deployment.snapshot_id,
    }


def build_live_portfolio_generation(namespace: str | None = None, *, generated_at: datetime | None = None) -> dict:
    """The cluster's workflows, its topology and one cross-layer graph per workflow. No failure is evaluated."""
    generated_at = generated_at or datetime.now(timezone.utc)
    workflows, deployment, public = _live_inputs(namespace)
    return _generation(workflows, deployment, public, generated_at)


def _generation(workflows, deployment, public, generated_at) -> dict:
    base = _base(public, deployment, generated_at)
    graphs = [build_cross_layer_graph(workflow, deployment) for workflow in workflows]
    return {
        METADATA_FILE: {
            **base,
            "artifactType": "LIVE_COMPONENT3_PORTFOLIO_INPUTS",
            "workflowIds": [workflow.workflow_id for workflow in workflows],
            "workflowBasis": public.get("basis"),
            "topology": public.get("topology"),
        },
        WORKFLOWS_FILE: {
            **base,
            "artifactType": "LIVE_COMPONENT3_PORTFOLIO_INPUTS",
            "workflows": [workflow.model_dump(by_alias=True, mode="json") for workflow in workflows],
        },
        DEPLOYMENT_FILE: deployment.model_dump(by_alias=True, mode="json"),
        CROSS_LAYER_FILE: {
            **base,
            "artifactType": "LIVE_COMPONENT3_CROSS_LAYER_GRAPHS",
            "workflowCount": len(graphs),
            "graphs": [_cross_layer_graph_export(graph) for graph in graphs],
        },
    }


def build_live_portfolio_results(
    namespace: str | None = None,
    failed_nodes: Sequence[str] = (),
    *,
    generated_at: datetime | None = None,
) -> dict:
    """The generation plus, for each selected worker (all when none is named), Member 3's portfolio result."""
    generated_at = generated_at or datetime.now(timezone.utc)
    workflows, deployment, public = _live_inputs(namespace)
    artifacts = _generation(workflows, deployment, public, generated_at)
    base = _base(public, deployment, generated_at)
    selected = _selected_nodes(deployment, failed_nodes)
    reports = [
        build_portfolio_failure_impact_report(predict_portfolio_failure_impact(workflows, deployment, node))
        for node in selected
    ]
    artifacts[RESULT_FILE] = {
        **base,
        "artifactType": "LIVE_COMPONENT3_PORTFOLIO_RESULTS",
        "totalWorkflows": len(workflows),
        "evaluatedNodes": list(selected),
        "results": [report.model_dump(by_alias=True, mode="json") for report in reports],
    }
    impacts = [
        predict_failure_impact(workflow, deployment, node).model_dump(by_alias=True, mode="json")
        for node in selected
        for workflow in workflows
    ]
    artifacts[COMPONENT4_HANDOFF_FILE] = {
        **base,
        "artifactType": "LIVE_COMPONENT3_TO_COMPONENT4_HANDOFF",
        "targetComponent": "recommendation_evaluation_validation",
        "invocationCount": len(impacts),
        "deploymentGraph": deployment.model_dump(by_alias=True, mode="json"),
        "failureImpactReports": impacts,
    }
    return artifacts

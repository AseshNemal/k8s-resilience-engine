"""Recommendation API: stage 5 for one application. Read-only: it reads the cluster once, runs every
candidate against every planned failure set, and returns the results for the page to replay. Nothing is
applied. Every answer is HTTP 200 with ``ok`` (the Docker Desktop SDK drops the body of other statuses).
"""

from fastapi import APIRouter, Request

from extension_v2.connect.checks import find_applications
from extension_v2.engine.prediction.service import workers_of
from extension_v2.engine.recommendation.inputs import build
from extension_v2.engine.recommendation.service import model_dict, recommend
from extension_v2.engine.topology.discovery import resolve
from extension_v2.engine.workflow_discovery.store import StoreError
from extension_v2.integrations.kubernetes.client import open_client
from extension_v2.integrations.status import ErrorCode, IntegrationError

router = APIRouter(prefix="/api/recommendation")

FORMAT = 1


def _fail(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


def _metrics(read):
    """metrics-server missing or not ready: memory and CPU in use stay unknown."""
    try:
        return read()
    except IntegrationError as error:
        if error.code is ErrorCode.CLUSTER_API_ERROR or error.code is ErrorCode.CLUSTER_FORBIDDEN:
            return None
        raise


@router.get("")
def recommendation(request: Request, namespace: str = "", mode: str = "expected", off: str = "") -> dict:
    """``namespace`` empty: the first application. ``mode``: ``expected`` (the kubelet evicts) or ``worst``
    (an overloaded worker fails). ``off``: plug-ins to leave out, comma separated."""
    s = request.app.state.settings
    opener = getattr(request.app.state, "open_cluster", None) or (lambda: open_client(s))
    try:
        with opener() as kube:
            uid = kube.cluster_uid()
            services, deployments = kube.list_services(), kube.list_deployments()
            applications = find_applications(services, deployments, s.system_namespaces)
            if not applications:
                return _fail("RECOMMENDATION_NO_APPLICATION", "the cluster has no application")
            namespace = namespace or sorted(applications)[0]
            if namespace not in applications:
                return _fail("RECOMMENDATION_UNKNOWN_APPLICATION", f"the cluster has no application in namespace {namespace!r}")
            pods, nodes = kube.list_pods(), kube.list_nodes()
            topology = resolve(namespace, services, pods, kube.list_replicasets(namespace), deployments, nodes)
            reads = {"autoscalers": kube.list_autoscalers(namespace), "budgets": kube.list_disruption_budgets(namespace),
                     "quotas": kube.list_quotas(namespace), "claims": kube.list_claims(namespace),
                     "node_usage": _metrics(kube.node_usage), "pod_usage": _metrics(lambda: kube.pod_usage(namespace))}
        workflows = [w for w in request.app.state.workflows.all() if w.cluster_uid == uid and w.namespace == namespace]
    except IntegrationError as error:
        return _fail(error.code.value, error.message)
    except StoreError as error:
        return _fail("WORKFLOWS_UNREADABLE", str(error))

    model = build(topology, workers_of(topology), pods, nodes, workflows=workflows, **reads)
    result = recommend(model, budget=s.prediction_max_scenarios, worst_case=mode == "worst",
                       off=frozenset(x for x in off.split(",") if x))
    return {"ok": True, "format": FORMAT, "clusterUid": uid, "namespace": namespace, "applications": sorted(applications),
            "notRead": [name for name, value in reads.items() if value is None],
            "model": model_dict(model), "run": result, "unresolved": list(topology.unresolved)}

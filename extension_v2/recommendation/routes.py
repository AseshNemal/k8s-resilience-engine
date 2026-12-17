"""Recommendation API: stage 5 for one application. Read-only: it reads the cluster once, runs every
candidate against every planned failure set, and returns the results. ``POST /scan`` runs it on a worker
thread and ``GET /scan/{id}`` reports the step it is on. Nothing is applied. Every answer is HTTP 200 with ``ok`` (the Docker Desktop SDK drops the body of other statuses).
"""

from fastapi import APIRouter, FastAPI, Request

from extension_v2.connect.checks import find_applications
from extension_v2.engine.prediction.service import workers_of
from extension_v2.engine.recommendation.inputs import build
from extension_v2.engine.recommendation.service import model_dict, recommend
from extension_v2.engine.topology.discovery import resolve
from extension_v2.engine.workflow_discovery.store import StoreError
from extension_v2.integrations.kubernetes.client import open_client
from extension_v2.integrations.status import ErrorCode, IntegrationError
from extension_v2.scans import Progress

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
    return run(request.app, namespace, mode, off, Progress())


@router.post("/scan")
def start_scan(request: Request, namespace: str = "", mode: str = "expected", off: str = "") -> dict:
    app = request.app
    return {"ok": True, "id": app.state.scans.start(lambda progress: run(app, namespace, mode, off, progress))}


@router.get("/scan/{scan_id}")
def read_scan(request: Request, scan_id: str) -> dict:
    return request.app.state.scans.read(scan_id)


def run(app: FastAPI, namespace: str, mode: str, off: str, progress: Progress) -> dict:
    s = app.state.settings
    opener = getattr(app.state, "open_cluster", None) or (lambda: open_client(s))
    step = progress.step
    try:
        step("Connecting to the cluster")
        with opener() as kube:
            uid = kube.cluster_uid()
            step("Reading Services and Deployments")
            services, deployments = kube.list_services(), kube.list_deployments()
            step("Reading Services and Deployments", f"{len(services)} Services · {len(deployments)} Deployments")
            applications = find_applications(services, deployments, s.system_namespaces)
            if not applications:
                return _fail("RECOMMENDATION_NO_APPLICATION", "the cluster has no application")
            namespace = namespace or sorted(applications)[0]
            if namespace not in applications:
                return _fail("RECOMMENDATION_UNKNOWN_APPLICATION", f"the cluster has no application in namespace {namespace!r}")
            step("Reading pods and workers", "every namespace: other workloads share the workers")
            pods, nodes, replicasets = kube.list_pods(), kube.list_nodes(), kube.list_replicasets(namespace)
            step("Reading pods and workers", f"{len(pods)} pods · {len(nodes)} nodes")
            step("Resolving where each pod runs")
            topology = resolve(namespace, services, pods, replicasets, deployments, nodes)
            step("Reading autoscalers, budgets, quotas and volumes")
            reads = {"autoscalers": kube.list_autoscalers(namespace), "budgets": kube.list_disruption_budgets(namespace),
                     "quotas": kube.list_quotas(namespace), "claims": kube.list_claims(namespace)}
            step("Reading memory and CPU in use", "Metrics API")
            reads |= {"node_usage": _metrics(kube.node_usage), "pod_usage": _metrics(lambda: kube.pod_usage(namespace))}
        step("Reading saved workflows")
        workflows = [w for w in app.state.workflows.all() if w.cluster_uid == uid and w.namespace == namespace]
        step("Reading saved workflows", f"{len(workflows)} for {namespace}")
    except IntegrationError as error:
        return _fail(error.code.value, error.message)
    except StoreError as error:
        return _fail("WORKFLOWS_UNREADABLE", str(error))

    step("Building the model", "capacity, requests and use per worker")
    model = build(topology, workers_of(topology), pods, nodes, workflows=workflows, **reads)

    def testing(name, candidate, tested, failures):
        if name == "Ranking":
            step(name, candidate)
        else:
            step(name, f"last: {candidate} · {failures} failures followed", tested)

    result = recommend(model, budget=s.prediction_max_scenarios, worst_case=mode == "worst",
                       off=frozenset(x for x in off.split(",") if x), progress=testing)
    return {"ok": True, "format": FORMAT, "clusterUid": uid, "namespace": namespace, "applications": sorted(applications),
            "notRead": [name for name, value in reads.items() if value is None],
            "model": model_dict(model), "run": result, "unresolved": list(topology.unresolved)}

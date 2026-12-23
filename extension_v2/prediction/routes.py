"""Failure prediction API: what every planned worker failure does to one application. Read-only.

One run reads the cluster once and checks every scenario. ``POST /scan`` runs it on a worker thread and
``GET /scan/{id}`` reports the step it is on, so the page shows progress while it runs, then the result. Workers, Services, pods and workflows are listed once and scenarios refer to them by index, so a
large cluster stays a small answer. Every answer is HTTP 200 with ``ok`` (the Docker Desktop SDK drops the
body of other statuses).
"""

from fastapi import APIRouter, FastAPI, Request

from extension_v2.connect.checks import find_applications
from extension_v2.engine.prediction.service import ALGORITHMS, predict
from extension_v2.engine.topology.discovery import resolve
from extension_v2.engine.workflow_discovery.compose import for_application
from extension_v2.engine.workflow_discovery.store import StoreError
from extension_v2.integrations.kubernetes.client import open_client
from extension_v2.integrations.status import IntegrationError
from extension_v2.scans import Progress

router = APIRouter(prefix="/api/prediction")

FORMAT = 1


def _fail(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


@router.get("")
def prediction(request: Request, namespace: str = "") -> dict:
    """``namespace`` empty: the first application, by name."""
    return run(request.app, namespace, Progress())


@router.post("/scan")
def start_scan(request: Request, namespace: str = "") -> dict:
    app = request.app
    return {"ok": True, "id": app.state.scans.start(lambda progress: run(app, namespace, progress))}


@router.get("/scan/{scan_id}")
def read_scan(request: Request, scan_id: str) -> dict:
    return request.app.state.scans.read(scan_id)


def run(app: FastAPI, namespace: str, progress: Progress) -> dict:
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
                return _fail("PREDICTION_NO_APPLICATION", "the cluster has no application")
            namespace = namespace or sorted(applications)[0]
            if namespace not in applications:
                return _fail("PREDICTION_UNKNOWN_APPLICATION", f"the cluster has no application in namespace {namespace!r}")
            step("Reading pods and workers", namespace)
            pods, replicasets, nodes = kube.list_pods(namespace), kube.list_replicasets(namespace), kube.list_nodes()
            step("Reading pods and workers", f"{len(pods)} pods · {len(nodes)} nodes")
            step("Resolving where each pod runs")
            topology = resolve(namespace, services, pods, replicasets, deployments, nodes)
        step("Reading saved workflows")
        workflows = for_application(app.state.workflows.all(), uid, namespace)
        step("Reading saved workflows", f"{len(workflows)} for {namespace}")
    except IntegrationError as error:
        return _fail(error.code.value, error.message)
    except StoreError as error:
        return _fail("WORKFLOWS_UNREADABLE", str(error))

    def checking(failed, n, total):
        step("Checking worker failures", " + ".join(failed) + " down", n, total)

    result = predict(topology, workflows, s.prediction_max_scenarios, checking)
    worker = {name: i for i, name in enumerate(result.workers)}
    service = {p.service: i for i, p in enumerate(topology.services)}
    pods, pod = [], {}
    for placement in topology.services:
        for p in placement.pods:
            if p.name not in pod:
                pod[p.name] = len(pods)
                pods.append({"name": p.name, "worker": worker.get(p.node), "node": p.node, "ready": p.ready,
                             "workload": p.workload})
    nodes = {n.name: n for n in topology.nodes}
    assessed = [i for i, b in enumerate(result.workflows) if b.assessed]  # scenario outcomes follow this order

    def svc(names) -> list[int]:
        return [service[n] for n in names if n in service]

    return {
        "ok": True, "format": FORMAT, "clusterUid": uid, "namespace": namespace, "applications": sorted(applications),
        "algorithms": list(ALGORITHMS),
        "workers": [{"name": n, "ready": nodes[n].ready, "zone": nodes[n].zone, "controlPlane": nodes[n].control_plane}
                    for n in result.workers],
        "services": [{"name": p.service, "pods": [pod[x.name] for x in p.pods],
                      "before": next(o.state for o in result.baseline if o.service == p.service)}
                     for p in topology.services],
        "pods": pods,
        "workflows": [{"id": b.workflow.id, "name": b.workflow.name, "source": b.workflow.source,
                       "required": svc(b.required), "optional": svc(b.optional), "assessed": b.assessed,
                       "brokenToday": list(b.broken_today)} for b in result.workflows],
        "plan": {"workers": result.plan.workers, "maxFailed": result.plan.max_failed, "scenarios": result.plan.total,
                 "complete": result.plan.complete, "budget": s.prediction_max_scenarios},
        "runMs": round(result.seconds * 1000, 3),
        "scenarios": [{
            "failed": [worker[n] for n in sc.failed],
            "lostPods": sorted({pod[x] for o in sc.services for x in o.lost}),
            "down": svc(o.service for o in sc.services if o.state == "down"),
            "degraded": svc(o.service for o in sc.services if o.state == "degraded"),
            "failedWorkflows": [{"workflow": i, "missing": svc(o.missing)}
                                for i, o in zip(assessed, sc.workflows) if not o.survives],
            "reducedWorkflows": [{"workflow": i, "lost": svc(o.reduced)}
                                 for i, o in zip(assessed, sc.workflows) if o.survives and o.reduced],
            "blastRadius": sc.blast_radius,
        } for sc in result.scenarios],
        "unresolved": list(topology.unresolved),
    }


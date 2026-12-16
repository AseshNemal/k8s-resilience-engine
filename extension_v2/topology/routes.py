"""Topology API: one application's Services, the pods behind them and the nodes they run on. Read-only.

Every answer is HTTP 200 with ``ok``, because the Docker Desktop SDK drops the body of other statuses.
"""

from fastapi import APIRouter, Request

from extension_v2.connect.checks import find_applications
from extension_v2.engine.topology.discovery import resolve
from extension_v2.engine.topology.placement_metrics import concentration, ready_per_node
from extension_v2.integrations.kubernetes.client import open_client
from extension_v2.integrations.status import IntegrationError

router = APIRouter(prefix="/api/topology")


@router.get("")
def topology(namespace: str, request: Request) -> dict:
    settings = request.app.state.settings
    opener = getattr(request.app.state, "open_cluster", None) or (lambda: open_client(settings))
    try:
        with opener() as kube:
            services, deployments = kube.list_services(namespace), kube.list_deployments(namespace)
            if namespace not in find_applications(services, deployments, settings.system_namespaces):
                return {"ok": False, "error": {"code": "TOPOLOGY_UNKNOWN_APPLICATION",
                                               "message": f"the cluster has no application in namespace {namespace!r}"}}
            result = resolve(namespace, services, kube.list_pods(namespace), kube.list_replicasets(namespace),
                             deployments, kube.list_nodes())
    except IntegrationError as error:
        return {"ok": False, "error": {"code": error.code.value, "message": error.message}}
    return {
        "ok": True,
        "namespace": namespace,
        "nodes": [{"name": n.name, "ready": n.ready, "controlPlane": n.control_plane, "zone": n.zone} for n in result.nodes],
        "services": [{
            "service": s.service,
            "concentration": concentration(s),
            "readyPerNode": ready_per_node(s),
            "pods": [{"name": p.name, "node": p.node, "ready": p.ready, "phase": p.phase, "workload": p.workload}
                     for p in s.pods],
        } for s in result.services],
        "unresolved": list(result.unresolved),
    }

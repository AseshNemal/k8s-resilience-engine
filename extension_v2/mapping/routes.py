"""Mapping API: one application's workflows, Services, pods and nodes, as the steps of the algorithms that
found them. Read-only.

Every answer is HTTP 200 with ``ok``, because the Docker Desktop SDK drops the body of other statuses.
Traces and the deployment are read apart: when traces cannot be read, the deployment steps still run.
"""

import dataclasses

from fastapi import APIRouter, Request

from extension_v2.connect.checks import find_applications
from extension_v2.engine.topology.discovery import resolve
from extension_v2.engine.workflow_discovery.service import discover_workflows
from extension_v2.engine.workflow_discovery.compose import for_application
from extension_v2.engine.workflow_discovery.store import StoreError
from extension_v2.integrations.kubernetes.client import open_client
from extension_v2.integrations.status import IntegrationError
from extension_v2.integrations.traces.jaeger import JaegerTraceSource
from extension_v2.mapping.steps import FORMAT, mapping_steps

router = APIRouter(prefix="/api/mapping")


def _error(error: IntegrationError) -> dict:
    return {"code": error.code.value, "message": error.message}


@router.get("")
def mapping(request: Request, namespace: str = "") -> dict:
    """``namespace`` empty: the first application, by name."""
    s = request.app.state.settings
    opener = getattr(request.app.state, "open_cluster", None) or (lambda: open_client(s))
    try:
        with opener() as kube:
            uid = kube.cluster_uid()
            services, deployments = kube.list_services(), kube.list_deployments()
            applications = find_applications(services, deployments, s.system_namespaces)
            if not applications:
                return {"ok": False, "error": {"code": "MAPPING_NO_APPLICATION", "message": "the cluster has no application"}}
            namespace = namespace or sorted(applications)[0]
            if namespace not in applications:
                return {"ok": False, "error": {"code": "MAPPING_UNKNOWN_APPLICATION",
                                               "message": f"the cluster has no application in namespace {namespace!r}"}}
            topology, topology_error = None, None
            try:
                topology = resolve(namespace, services, kube.list_pods(namespace), kube.list_replicasets(namespace),
                                   deployments, kube.list_nodes())
            except IntegrationError as error:
                topology_error = _error(error)
        saved = for_application(request.app.state.workflows.all(), uid, namespace)
        rejected = request.app.state.workflows.rejected(uid)
    except IntegrationError as error:
        return {"ok": False, "error": _error(error)}
    except StoreError as error:
        return {"ok": False, "error": {"code": "WORKFLOWS_UNREADABLE", "message": str(error)}}

    traces, discovery, discovery_error = None, None, None
    trace_opener = getattr(request.app.state, "open_traces", None) or (
        lambda: JaegerTraceSource(s.jaeger_url, s.request_timeout))
    try:
        with trace_opener() as source:
            batch = source.read_traces(s.trace_lookback_seconds, s.trace_max_services, s.trace_per_service)
        traces = len(batch.traces)
        discovery = discover_workflows(batch.traces, applications, required_share=s.workflow_required_share,
                                       min_requests=s.workflow_min_requests)
        # A suggestion a person rejected is not offered again.
        discovery = dataclasses.replace(discovery, workflows=tuple(w for w in discovery.workflows if w.key not in rejected))
    except IntegrationError as error:
        discovery_error = _error(error)

    return {
        "ok": True, "format": FORMAT, "clusterUid": uid, "namespace": namespace, "applications": sorted(applications),
        "lookbackMinutes": s.trace_lookback_seconds // 60,
        "steps": mapping_steps(namespace, saved=saved, traces=traces, discovery=discovery,
                               discovery_error=discovery_error, required_share=s.workflow_required_share,
                               topology=topology, topology_error=topology_error),
    }



def _sample(usage) -> dict:
    return {"nano": usage.nano, "bytes": usage.bytes, "time": usage.time}


@router.get("/usage")
def usage(request: Request, namespace: str, cluster: str) -> dict:
    """CPU and memory now, from the Metrics API (metrics-server): a measurement, not an algorithm. A node or pod
    metrics-server has not measured is left out, so the page shows it as unknown, never as zero."""
    s = request.app.state.settings
    opener = getattr(request.app.state, "open_cluster", None) or (lambda: open_client(s))
    try:
        with opener() as kube:
            if kube.cluster_uid() != cluster:
                return {"ok": False, "error": {"code": "CLUSTER_CHANGED", "message": "another cluster is connected now"}}
            nodes, pods = kube.node_usage(), kube.pod_usage(namespace)
    except IntegrationError as error:
        if error.code.value == "CLUSTER_API_ERROR":  # 404 or 503: the Metrics API is not served
            return {"ok": False, "error": {"code": "METRICS_UNAVAILABLE",
                                           "message": "CPU and memory need metrics-server running in the cluster"}}
        return {"ok": False, "error": _error(error)}
    return {"ok": True, "nodes": {u.name: _sample(u) for u in nodes}, "pods": {u.name: _sample(u) for u in pods}}

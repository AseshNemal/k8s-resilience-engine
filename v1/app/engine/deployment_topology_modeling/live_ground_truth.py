"""Scores the topology model against the CONNECTED cluster's own answers, read now.

The live counterpart of ``ground_truth_evaluation`` (which scores stored KinD recordings). The model is the same code the
tool runs (``pods_from_objects`` -> ``resolve_service_ownership`` -> ``analyze_replica_concentration``), fed the
namespace's pods, nodes, Services, ReplicaSets and Deployments. Its answers are compared with references the model never
reads, all from the same API server in the same request:

- service -> pod:  the Service's EndpointSlices (``kubernetes.io/service-name``), each endpoint's ``targetRef`` pod.
                   Kubernetes' endpoints controller computes these from the Service selector, independently of the model.
- pod -> node:     the ``nodeName`` the endpoints controller recorded on each of those endpoints.
- owner:           per Deployment, the pods the API server returns for its own label selector
                   (``GET pods?labelSelector=...``), not the ownerReferences the model walks.

Exposure is not scored here: it needs a real node failure, and those are the connected cluster's recorded experiments
(``/api/recommendations/cluster-experiments``). Nothing is stored or substituted. A measure with nothing to compare is
``None`` (unknown), never 100%.
"""

import time
from typing import Any
from urllib.parse import quote, urlencode

from app.engine.deployment_topology_modeling import discovery
from app.engine.deployment_topology_modeling.ground_truth_evaluation import _map_counts
from app.engine.deployment_topology_modeling.live_state.cluster_state_parser import nodes_from_objects, pods_from_objects
from app.engine.deployment_topology_modeling.live_state.concentration_analyzer import analyze_replica_concentration
from app.engine.deployment_topology_modeling.live_state.ownership_resolver import resolve_service_ownership

REFERENCES = {
    "service_pod": "EndpointSlices of each Service (kubernetes.io/service-name), endpoint targetRef",
    "pod_node": "nodeName recorded by the endpoints controller on each endpoint",
    "owner": "the API server's own label-selector query per Deployment",
}


def _ns_path(namespace: str, group: str, kind: str) -> str:
    return f"/{group}/namespaces/{quote(namespace, safe='')}/{kind}"


def _endpoint_truth(slices: list[dict]) -> tuple[dict[str, str], dict[str, str]]:
    """pod -> service and pod -> node, as the endpoints controller published them."""
    pod_service: dict[str, str] = {}
    pod_node: dict[str, str] = {}
    for item in slices:
        service = ((item.get("metadata") or {}).get("labels") or {}).get("kubernetes.io/service-name")
        if not service:
            continue
        for endpoint in item.get("endpoints") or []:
            ref = endpoint.get("targetRef") or {}
            if ref.get("kind") != "Pod" or not ref.get("name"):
                continue
            pod_service[ref["name"]] = service
            if endpoint.get("nodeName"):
                pod_node[ref["name"]] = endpoint["nodeName"]
    return pod_service, pod_node


def _owner_truth(source, namespace: str, deployments: list[dict]) -> dict[str, str]:
    """pod -> Deployment from the API server's label-selector query for each Deployment's own selector."""
    truth: dict[str, str] = {}
    for item in deployments:
        name = (item.get("metadata") or {}).get("name")
        selector = ((item.get("spec") or {}).get("selector") or {}).get("matchLabels") or {}
        if not name or not selector:
            continue
        query = urlencode({"labelSelector": ",".join(f"{k}={v}" for k, v in sorted(selector.items()))})
        for pod in source.list_objects("pods", f"{_ns_path(namespace, 'api/v1', 'pods')}?{query}"):
            pod_name = (pod.get("metadata") or {}).get("name")
            if pod_name:
                truth[pod_name] = name
    return truth


def _ratio(count: tuple[int, int]) -> float | None:
    return None if count[1] == 0 else count[0] / count[1]


def evaluate_live_ground_truth(namespace: str) -> dict[str, Any]:
    """The model's Service -> Pod -> Node -> Deployment answers for one namespace, against the cluster's own references.

    An unreadable cluster is the same coded error as every other live read (never a stored answer)."""
    from app.integrations.kubernetes.client import ClusterAccessError

    try:
        return _evaluate(namespace)
    except ClusterAccessError as exc:
        raise discovery.classify_access_error(exc) from None


def _evaluate(namespace: str) -> dict[str, Any]:
    if not discovery.NAMESPACE_PATTERN.match((namespace or "").strip()):
        raise discovery.DiscoveryError("INVALID_NAMESPACE", "The namespace is not a valid Kubernetes namespace name.",
                                       http_status=422)
    source = discovery.get_cluster_source()
    start = time.perf_counter()
    pod_objects = source.list_objects("pods", _ns_path(namespace, "api/v1", "pods"))
    node_objects = source.list_objects("nodes", "/api/v1/nodes")
    services = source.list_objects("services", _ns_path(namespace, "api/v1", "services"))
    replica_sets = source.list_objects("replicasets", _ns_path(namespace, "apis/apps/v1", "replicasets"))
    deployments = source.list_objects("deployments", _ns_path(namespace, "apis/apps/v1", "deployments"))

    nodes = nodes_from_objects(node_objects, pod_objects)
    pods = pods_from_objects(pod_objects, namespace)
    workloads = resolve_service_ownership(pods, services, replica_sets=replica_sets, deployments=deployments, namespace=namespace)
    analyzed = analyze_replica_concentration(workloads, {n.name: n.ready for n in nodes})
    runtime_ms = round((time.perf_counter() - start) * 1000.0, 2)

    predicted_pod_service = {pod["name"]: svc["name"] for svc in analyzed for pod in svc["pods"]}
    predicted_pod_node = {p.name: p.node for p in pods if p.node}
    predicted_owner = {r["name"]: r["deploymentName"] for w in workloads.values() for r in w["pods"] if r.get("deploymentName")}

    slices = source.list_objects("endpointslices", _ns_path(namespace, "apis/discovery.k8s.io/v1", "endpointslices"))
    truth_pod_service, truth_pod_node = _endpoint_truth(slices)
    truth_owner = _owner_truth(source, namespace, deployments)

    # pod -> node is checked for the pods the endpoints controller placed; a pod that no Service selects has no
    # independent reference here, so it is not counted (in either direction).
    predicted_endpoint_nodes = {name: node for name, node in predicted_pod_node.items() if name in truth_pod_node}
    counts = {
        "service_pod": _map_counts(predicted_pod_service, truth_pod_service),
        "pod_node": _map_counts(predicted_endpoint_nodes, truth_pod_node),
        "owner": _map_counts(predicted_owner, truth_owner),
    }
    mismatches = {
        "service_pod": sorted(k for k in set(truth_pod_service) | set(predicted_pod_service)
                              if truth_pod_service.get(k) != predicted_pod_service.get(k)),
        "pod_node": sorted(k for k in truth_pod_node if predicted_pod_node.get(k) != truth_pod_node[k]),
        "owner": sorted(k for k in set(truth_owner) | set(predicted_owner) if truth_owner.get(k) != predicted_owner.get(k)),
    }
    return {
        "ground_truth_source": "live",
        "namespace": namespace,
        "cluster": {"fingerprint": source.connection_fingerprint()},
        "references": REFERENCES,
        "pods_evaluated": len(pod_objects),
        "services_evaluated": len(analyzed),
        "counts": {k: {"correct": c, "compared": n} for k, (c, n) in counts.items()},
        "accuracy": {k: _ratio(v) for k, v in counts.items()},
        "mismatches": mismatches,
        "exposure": None,
        "exposure_note": "Exposure needs a real node failure: see this cluster's recorded experiments.",
        "runtime_ms": runtime_ms,
    }

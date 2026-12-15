"""In-memory Kubernetes and Jaeger APIs, served through ``httpx.MockTransport``. No network, no kubeconfig."""

import httpx


def kubernetes_api(objects: dict[str, list[dict]], *, status: dict[str, int] | None = None) -> httpx.MockTransport:
    """``objects`` maps a list path (``/api/v1/pods``) to its items; ``status`` forces an HTTP status for a path."""
    status = status or {}

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in status:
            return httpx.Response(status[path])
        if path == "/api/v1/namespaces/kube-system":
            return httpx.Response(200, json={"metadata": {"name": "kube-system", "uid": "uid-kube-system"}})
        if path in objects:
            return httpx.Response(200, json={"items": objects[path], "metadata": {}})
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def jaeger_api(traces_by_service: dict[str, list[dict]]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/services":
            return httpx.Response(200, json={"data": [*traces_by_service, "jaeger-all-in-one"]})
        if request.url.path == "/api/traces":
            return httpx.Response(200, json={"data": traces_by_service.get(request.url.params["service"], [])})
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def jaeger_trace(trace_id: str, spans: list[tuple[str, str | None, str, str]]) -> dict:
    """A Jaeger trace from ``(span_id, parent_id, service, operation)`` tuples."""
    services = sorted({service for _, _, service, _ in spans})
    process_ids = {service: f"p{index}" for index, service in enumerate(services)}
    return {
        "traceID": trace_id,
        "processes": {pid: {"serviceName": service} for service, pid in process_ids.items()},
        "spans": [
            {
                "traceID": trace_id,
                "spanID": span_id,
                "operationName": operation,
                "processID": process_ids[service],
                "references": [{"refType": "CHILD_OF", "spanID": parent}] if parent else [],
                "startTime": 1,
                "duration": 1,
                "tags": [{"key": "span.kind", "value": "server"}],
            }
            for span_id, parent, service, operation in spans
        ],
    }

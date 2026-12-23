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
    """Jaeger API v3. A service with no traces answers 404, as Jaeger 2 does."""
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/services":
            return httpx.Response(200, json={"services": [*traces_by_service, "jaeger"]})
        if request.url.path == "/api/v3/traces":
            found = traces_by_service.get(request.url.params["query.service_name"], [])
            if not found:
                return httpx.Response(404, json={"error": {"httpCode": 404, "message": "No traces found"}})
            return httpx.Response(200, json={"result": {"resourceSpans": [rs for trace in found for rs in trace]}})
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def jaeger_trace(trace_id: str, spans: list[tuple]) -> list[dict]:
    """One trace as OTLP ``resourceSpans`` from ``(span_id, parent_id, service, operation[, attributes])``
    tuples. An ``"error"`` attribute set to ``True`` becomes an error status instead of an attribute."""
    resource_spans = []
    for span_id, parent, service, operation, *rest in spans:
        attributes = dict(rest[0]) if rest else {}
        error = attributes.pop("error", False) is True
        raw = {
            "traceId": trace_id, "spanId": span_id, "parentSpanId": parent or "", "name": operation,
            "kind": 2, "startTimeUnixNano": "1000", "endTimeUnixNano": "3000",
            "attributes": [{"key": k, "value": {"stringValue": str(v)}} for k, v in attributes.items()],
        }
        if error:
            raw["status"] = {"code": 2}
        resource_spans.append({
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
            "scopeSpans": [{"spans": [raw]}],
        })
    return resource_spans

"""Convert Jaeger API v3 answers (OpenTelemetry OTLP JSON) into ``Trace`` objects.

One answer can hold spans of several traces and services; spans are grouped by trace ID. Jaeger 1 sends
span kind and status code as enum names, Jaeger 2 as numbers; both are accepted.
"""

from collections import defaultdict

from extension_v2.integrations.traces.models import Span, Trace

KINDS = {1: "internal", 2: "server", 3: "client", 4: "producer", 5: "consumer",
         "SPAN_KIND_INTERNAL": "internal", "SPAN_KIND_SERVER": "server", "SPAN_KIND_CLIENT": "client",
         "SPAN_KIND_PRODUCER": "producer", "SPAN_KIND_CONSUMER": "consumer"}
ERROR_CODES = {2, "STATUS_CODE_ERROR"}


def _value(value: dict) -> str:
    for key in ("stringValue", "intValue", "boolValue", "doubleValue"):
        if key in value:
            return str(value[key])
    return ""


def _attributes(items: list | None) -> dict[str, str]:
    return {str(a["key"]): _value(a.get("value") or {}) for a in items or [] if isinstance(a, dict) and a.get("key")}


def _int(value: object) -> int | None:
    try:
        return int(value)  # OTLP JSON sends 64-bit numbers as strings
    except (TypeError, ValueError):
        return None


def _span(raw: dict, service: str, resource: dict[str, str]) -> Span:
    start, end = _int(raw.get("startTimeUnixNano")), _int(raw.get("endTimeUnixNano"))
    return Span(
        trace_id=str(raw.get("traceId", "")),
        span_id=str(raw.get("spanId", "")),
        parent_id=str(raw["parentSpanId"]) if raw.get("parentSpanId") else None,
        service=service,
        operation=str(raw.get("name", "")),
        kind=KINDS.get(raw.get("kind")),
        start_us=start // 1000 if start is not None else None,
        duration_us=(end - start) // 1000 if start is not None and end is not None else None,
        error=(raw.get("status") or {}).get("code") in ERROR_CODES,
        tags=_attributes(raw.get("attributes")),
        pod_uid=resource.get("k8s.pod.uid") or None,
        pod_name=resource.get("k8s.pod.name") or resource.get("host.name") or None,
    )


def traces_from_otlp(result: dict) -> list[Trace]:
    spans: dict[str, list[Span]] = defaultdict(list)
    for resource_spans in result.get("resourceSpans") or []:
        resource = _attributes((resource_spans.get("resource") or {}).get("attributes"))
        service = resource.get("service.name", "")
        for scope_spans in resource_spans.get("scopeSpans") or []:
            for raw in scope_spans.get("spans") or []:
                if isinstance(raw, dict) and raw.get("traceId"):
                    spans[str(raw["traceId"])].append(_span(raw, service, resource))
    return [Trace(trace_id=trace_id, spans=tuple(items)) for trace_id, items in spans.items()]

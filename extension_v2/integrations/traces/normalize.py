"""Convert Jaeger query API traces (``/api/traces``) into ``Trace`` objects.

Only ``CHILD_OF`` references set a parent. ``FOLLOWS_FROM`` references, used for asynchronous work,
are not followed, so a span reached only that way appears as a separate root.
"""

from extension_v2.integrations.traces.models import Span, Trace


def _parent_id(raw: dict) -> str | None:
    for reference in raw.get("references") or []:
        if reference.get("refType") == "CHILD_OF" and reference.get("spanID"):
            return str(reference["spanID"])
    return None


def _span(raw: dict, trace_id: str, processes: dict) -> Span:
    tags = {str(tag.get("key")): str(tag.get("value")) for tag in raw.get("tags") or [] if tag.get("key")}
    process = processes.get(raw.get("processID")) or {}
    return Span(
        trace_id=trace_id,
        span_id=str(raw.get("spanID", "")),
        parent_id=_parent_id(raw),
        service=str(process.get("serviceName", "")),
        operation=str(raw.get("operationName", "")),
        kind=tags.get("span.kind"),
        start_us=raw.get("startTime"),
        duration_us=raw.get("duration"),
        error=tags.get("error") == "True" or tags.get("otel.status_code") == "ERROR",
        tags=tags,
    )


def trace_from_jaeger(raw: dict) -> Trace:
    trace_id = str(raw.get("traceID", ""))
    processes = raw.get("processes") or {}
    return Trace(trace_id=trace_id, spans=tuple(_span(span, trace_id, processes) for span in raw.get("spans") or []))

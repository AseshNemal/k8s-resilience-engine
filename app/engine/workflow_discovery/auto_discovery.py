"""Root-Span Grouping: group traces by the request that started them.

Input: traces, and a test that says whether a trace service belongs to an application. Output: one group
per entry service and operation, with one request per trace: the entry span and the spans below it. The
entry span is the first application span met from the root, breadth first, so a request that enters
through a gateway (Istio's ingress gateway, a system service) is grouped under the application service the
gateway called, and the gateway is not part of the workflow.

An operation is the HTTP method and route when the span reports them, with path segments that look like
identifiers (numbers, long hex, UUIDs) merged into ``{id}``; otherwise the span name. Health, readiness,
metrics and static-file requests are not workflows and are left out. Limitation: a route that carries an
identifier of another shape (a slug, a user name) is not merged and appears as several operations.
"""

import re
from collections import defaultdict, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from extension_v2.integrations.traces.models import Span, Trace

NOT_WORKFLOWS = frozenset({"/health", "/healthz", "/_healthz", "/livez", "/readyz", "/ready", "/metrics", "/favicon.ico"})
IDENTIFIER = re.compile(r"\d+|[0-9a-f]{12,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


@dataclass(frozen=True)
class Request:
    trace_id: str
    entry: Span
    spans: tuple[Span, ...]
    """The entry span and every span below it."""


@dataclass(frozen=True)
class RootGroup:
    entry_service: str
    """The trace service name of the entry span."""
    operation: str
    requests: tuple[Request, ...]


def root_span(trace: Trace) -> Span | None:
    """The span without a parent, else one whose parent is missing from the trace (an untraced caller)."""
    ids = {span.span_id for span in trace.spans}
    return next((s for s in trace.spans if s.parent_id is None), None) or next(
        (s for s in trace.spans if s.parent_id not in ids), None)


def _children(trace: Trace) -> dict[str, list[Span]]:
    children: dict[str, list[Span]] = defaultdict(list)
    for span in trace.spans:
        if span.parent_id:
            children[span.parent_id].append(span)
    for spans in children.values():
        spans.sort(key=lambda s: s.start_us or 0)
    return children


def _walk(start: Span, children: dict[str, list[Span]]):
    """Spans from ``start`` down, breadth first; a malformed trace may contain a cycle, so each is met once."""
    queue, seen = deque([start]), set()
    while queue:
        span = queue.popleft()
        if span.span_id in seen:
            continue
        seen.add(span.span_id)
        yield span
        queue.extend(children[span.span_id])


def entry_request(trace: Trace, is_application: Callable[[str], bool]) -> Request | None:
    root = root_span(trace)
    if root is None:
        return None
    children = _children(trace)
    entry = next((s for s in _walk(root, children) if is_application(s.service)), None)
    if entry is None:
        return None
    return Request(trace.trace_id, entry, tuple(_walk(entry, children)))


def operation(span: Span) -> str | None:
    """The span's operation, or ``None`` when the request is not a workflow."""
    tags = span.tags
    method = tags.get("http.request.method") or tags.get("http.method")
    route = tags.get("http.route") or tags.get("url.template")
    target = route or tags.get("http.target") or tags.get("url.path") or tags.get("http.url") or tags.get("url.full")
    if method and target:
        path = urlsplit(target).path or "/"
        if path.rstrip("/") in NOT_WORKFLOWS or path.startswith("/static/"):
            return None
        if not route:
            path = "/".join("{id}" if IDENTIFIER.fullmatch(part) else part for part in path.split("/"))
        return f"{method.upper()} {path}"
    return span.operation or None


def group_by_entry(traces: Sequence[Trace], is_application: Callable[[str], bool]) -> list[RootGroup]:
    """Groups, most requests first. Traces with no application span or no workflow operation are left out."""
    groups: dict[tuple[str, str], list[Request]] = defaultdict(list)
    for trace in traces:
        request = entry_request(trace, is_application)
        name = operation(request.entry) if request else None
        if name:
            groups[(request.entry.service, name)].append(request)
    return sorted((RootGroup(service, name, tuple(found)) for (service, name), found in groups.items()),
                  key=lambda g: (-len(g.requests), g.entry_service, g.operation))

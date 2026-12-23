"""Call-Graph Extraction: which service calls which, within the requests of one workflow.

Input: requests from Root-Span Grouping. Output: one edge per caller and callee service, with the number of
requests it appeared in. An edge is a span whose parent span belongs to another service; calls inside one
service are not edges. Limitation: a call to a service that sends no spans is not seen, and a span whose
parent was lost from the trace starts no edge.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from extension_v2.engine.workflow_discovery.auto_discovery import Request


@dataclass(frozen=True)
class CallEdge:
    caller: str
    callee: str
    requests: int


def extract_calls(requests: Sequence[Request]) -> list[CallEdge]:
    """Edges sorted by caller and callee, between trace service names."""
    counts: Counter[tuple[str, str]] = Counter()
    for request in requests:
        services = {span.span_id: span.service for span in request.spans}
        counts.update({
            (services[span.parent_id], span.service) for span in request.spans
            if span.parent_id in services and services[span.parent_id] != span.service
        })
    return [CallEdge(caller, callee, n) for (caller, callee), n in sorted(counts.items())]

"""Frequency Classification: a candidate role for each service of one workflow, from how often it takes part.

Input: the requests of one workflow (a Root-Span Grouping group) and a required share. Output: per
service, the share of requests it appears in; at or above the required share it is a *required*
candidate, below it an *optional* candidate. Error counts are reported beside the role and do not change
it.

Limitation: taking part is not depending. A service called on every request may still be optional (the
caller tolerates its failure), and sampling or a lost span can make a required service look optional. The
result is therefore a candidate, never a confirmed dependency.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from extension_v2.engine.workflow_discovery.auto_discovery import Request
from extension_v2.integrations.traces.models import Span


@dataclass(frozen=True)
class ServiceEvidence:
    service: str
    """The trace service name."""
    role: str
    requests: int
    """Requests the service took part in."""
    share: float
    errors: int
    """Requests in which a span of the service failed."""
    failed_with: int
    """Of those, requests whose entry span failed too: the error reached the user."""


def failed(span: Span) -> bool:
    """An error status, or an HTTP 5xx answer, which some tracers report without setting the status."""
    status = span.tags.get("http.response.status_code") or span.tags.get("http.status_code") or ""
    return span.error or span.tags.get("error") == "true" or (status.isdigit() and int(status) >= 500)


def classify(requests: Sequence[Request], required_share: float) -> list[ServiceEvidence]:
    """Services sorted required first, then by share. ``requests`` must not be empty."""
    if not requests:
        raise ValueError("a workflow without requests cannot be classified")
    seen: dict[str, int] = {}
    errors: dict[str, int] = {}
    failed_with: dict[str, int] = {}
    for request in requests:
        request_failed = failed(request.entry)
        for service in {span.service for span in request.spans}:
            seen[service] = seen.get(service, 0) + 1
        for service in {span.service for span in request.spans if failed(span)}:
            errors[service] = errors.get(service, 0) + 1
            failed_with[service] = failed_with.get(service, 0) + request_failed
    total = len(requests)
    result = [
        ServiceEvidence(service, "required" if count / total >= required_share else "optional", count,
                        count / total, errors.get(service, 0), failed_with.get(service, 0))
        for service, count in seen.items()
    ]
    return sorted(result, key=lambda e: (e.role != "required", -e.share, e.service))

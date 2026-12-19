"""Workflow discovery's public interface: observed workflows from traces, linked to the cluster's Services.

Root-Span Grouping finds the workflows, Frequency Classification gives each service a candidate role and
Call-Graph Extraction finds who calls whom;
this module links trace service names to Kubernetes Services (``integrations.traces.matcher``) and keeps
each workflow inside one application. A trace service that matches no Service of that application is
reported as unlinked, never guessed.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from extension_v2.engine.workflow_discovery.auto_discovery import group_by_entry
from extension_v2.engine.workflow_discovery.dependency_classifier import ServiceEvidence, classify
from extension_v2.engine.workflow_discovery.interaction_extractor import extract_calls
from extension_v2.integrations.kubernetes.models import Service
from extension_v2.integrations.traces.matcher import match_services
from extension_v2.integrations.traces.models import Trace


@dataclass(frozen=True)
class ObservedService:
    service: str
    """The Kubernetes Service name."""
    evidence: ServiceEvidence


@dataclass(frozen=True)
class ObservedWorkflow:
    namespace: str
    entry_service: str
    """The Kubernetes Service that received the request."""
    operation: str
    requests: int
    enough: bool
    """At least the minimum number of requests: fewer make every service look required."""
    services: tuple[ObservedService, ...]
    calls: tuple[tuple[str, str, int], ...]
    """``(caller, callee, requests)`` between Kubernetes Service names; calls to unlinked services are left out."""
    unlinked: tuple[str, ...]
    """Trace services that took part but match no Service of this application."""
    trace_ids: tuple[str, ...] = ()
    """The traces of its requests, so a live view can say which group each new request joined."""

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.namespace, self.entry_service, self.operation)


@dataclass(frozen=True)
class UnlinkedEntry:
    trace_service: str
    operation: str
    requests: int
    namespaces: tuple[str, ...]
    """Applications that have a Service of this name; several means the name cannot tell them apart."""
    trace_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Discovery:
    workflows: tuple[ObservedWorkflow, ...]
    unlinked: tuple[UnlinkedEntry, ...]


def discover_workflows(
    traces: Sequence[Trace],
    applications: Mapping[str, Sequence[Service]],
    *,
    required_share: float,
    min_requests: int,
) -> Discovery:
    """``applications`` maps each application namespace to its Services, as read from the cluster."""
    trace_services = sorted({span.service for trace in traces for span in trace.spans})
    matches = match_services(trace_services, [s for services in applications.values() for s in services])
    linked: dict[str, dict[str, str]] = defaultdict(dict)  # trace service → namespace → Service name
    for (namespace, name), trace_service in matches.items():
        if trace_service is not None:
            linked[trace_service][namespace] = name

    workflows, unlinked = [], []
    for group in group_by_entry(traces, lambda name: name in linked):
        homes = linked[group.entry_service]
        if len(homes) != 1:
            unlinked.append(UnlinkedEntry(group.entry_service, group.operation, len(group.requests), tuple(sorted(homes)),
                                          tuple(r.trace_id for r in group.requests)))
            continue
        [(namespace, entry)] = homes.items()
        services, strangers = [], []
        for evidence in classify(group.requests, required_share):
            name = linked.get(evidence.service, {}).get(namespace)
            if name is None:
                strangers.append(evidence.service)
            else:
                services.append(ObservedService(name, evidence))
        services.sort(key=lambda o: o.service != entry)  # the entry service first; the sort is stable
        local = {trace: names[namespace] for trace, names in linked.items() if namespace in names}
        calls = tuple((local[c.caller], local[c.callee], c.requests) for c in extract_calls(group.requests)
                      if c.caller in local and c.callee in local)
        workflows.append(ObservedWorkflow(
            namespace, entry, group.operation, len(group.requests), len(group.requests) >= min_requests,
            tuple(services), calls, tuple(sorted(strangers)), tuple(r.trace_id for r in group.requests),
        ))
    return Discovery(tuple(workflows), tuple(unlinked))

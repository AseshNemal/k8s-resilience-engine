"""Mesh Span Attribution: give spans a mesh proxy reported the name of the Service they belong to.

Linkerd's proxies report every span under one service name (``linkerd-proxy``) and say which pod sent it
(resource ``k8s.pod.uid`` and ``host.name``). A proxy span is renamed ``<Service>.<namespace>`` (the form the
matcher links) when its pod is found in the cluster, by UID first and else by a name only one namespace
has, and exactly one Service of the pod's namespace selects that pod. Otherwise it keeps the proxy name and
is reported as unlinked, never guessed: a pod that has since been replaced, or that several Services
select, cannot be attributed.

``AttributingTraceSource`` applies this to everything read from Jaeger, so every page sees Service names.
"""

import dataclasses
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable

from extension_v2.integrations.kubernetes.client import KubernetesClient
from extension_v2.integrations.kubernetes.models import Pod, Service
from extension_v2.integrations.traces.models import Trace, TraceBatch

PROXY_SERVICES = frozenset({"linkerd-proxy"})
INDEX_TTL = 10.0
"""Pods change while tracing turns on; the cluster is read again after this many seconds, not on every poll."""
MISS_REFRESH = 2.0
"""A pod not found is looked for once more in a fresh read, if the last read is at least this old."""


def _selected(service: Service, pod: Pod) -> bool:
    return bool(service.selector) and all(pod.labels.get(k) == v for k, v in service.selector.items())


class PodIndex:
    """Pod → the one Service that selects it, from a cluster read at most every ``INDEX_TTL`` seconds."""

    def __init__(self, open_cluster: Callable[[], KubernetesClient], clock: Callable[[], float] = time.monotonic) -> None:
        self._open, self._clock = open_cluster, clock
        self._lock = threading.Lock()
        self._read_at: float | None = None
        self._by_uid: dict[str, str] = {}
        self._by_name: dict[str, str] = {}

    def build(self, pods: Iterable[Pod], services: Iterable[Service]) -> None:
        by_namespace: dict[str, list[Service]] = defaultdict(list)
        for service in services:
            by_namespace[service.namespace].append(service)
        by_uid, by_name, names_seen = {}, {}, defaultdict(int)
        for pod in pods:
            names_seen[pod.name] += 1
            owners = [s for s in by_namespace[pod.namespace] if _selected(s, pod)]
            if len(owners) != 1:
                continue
            label = f"{owners[0].name}.{pod.namespace}"
            if pod.uid:
                by_uid[pod.uid] = label
            by_name[pod.name] = label
        self._by_uid = by_uid
        self._by_name = {name: label for name, label in by_name.items() if names_seen[name] == 1}

    def _refresh(self) -> None:
        with self._open() as kube:
            self.build(kube.list_pods(), kube.list_services())
        self._read_at = self._clock()

    def _find(self, pod_uid: str | None, pod_name: str | None) -> str | None:
        return (self._by_uid.get(pod_uid or "") or self._by_name.get(pod_name or "")) or None

    def lookup(self, pod_uid: str | None, pod_name: str | None) -> str | None:
        with self._lock:
            if self._read_at is None or self._clock() - self._read_at > INDEX_TTL:
                self._refresh()
            found = self._find(pod_uid, pod_name)
            if found is None and self._clock() - self._read_at >= MISS_REFRESH:
                self._refresh()
                found = self._find(pod_uid, pod_name)
            return found


def attribute(traces: Iterable[Trace], index: PodIndex) -> tuple[Trace, ...]:
    result = []
    for trace in traces:
        if not any(span.service in PROXY_SERVICES for span in trace.spans):
            result.append(trace)
            continue
        spans = tuple(
            dataclasses.replace(span, service=index.lookup(span.pod_uid, span.pod_name) or span.service)
            if span.service in PROXY_SERVICES else span
            for span in trace.spans
        )
        result.append(Trace(trace.trace_id, spans))
    return tuple(result)


def open_attributing(settings, index: PodIndex) -> "AttributingTraceSource":
    from extension_v2.integrations.traces.jaeger import JaegerTraceSource
    return AttributingTraceSource(JaegerTraceSource(settings.jaeger_url, settings.request_timeout), index)


class AttributingTraceSource:
    """A trace source whose proxy spans carry Service names; other spans pass through unchanged."""

    LIST_LOOKBACK = 3600

    def __init__(self, inner, index: PodIndex) -> None:
        self._inner, self._index = inner, index

    def __enter__(self) -> "AttributingTraceSource":
        return self

    def __exit__(self, *exc: object) -> None:
        self._inner.close()

    def close(self) -> None:
        self._inner.close()

    def read_trace(self, trace_id: str) -> Trace | None:
        trace = self._inner.read_trace(trace_id)
        return attribute([trace], self._index)[0] if trace else None

    def read_traces(self, lookback_seconds: int, max_services: int, per_service: int) -> TraceBatch:
        batch = self._inner.read_traces(lookback_seconds, max_services, per_service)
        if not set(batch.services) & PROXY_SERVICES:
            return batch
        traces = attribute(batch.traces, self._index)
        names = {s for s in batch.services if s not in PROXY_SERVICES}
        names |= {span.service for trace in traces for span in trace.spans}
        return TraceBatch(traces, tuple(sorted(names)), batch.skipped_services)

    def list_services(self) -> list[str]:
        names = self._inner.list_services()
        if not set(names) & PROXY_SERVICES:
            return names
        return list(self.read_traces(self.LIST_LOOKBACK, 50, 50).services)

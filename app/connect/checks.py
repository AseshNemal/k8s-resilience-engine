"""The connection checks, run in order, and the per-application trace coverage they produce.

Each check reads a real system and reports what it found. A check whose input failed is skipped with the
reason; nothing is assumed. Tracing found inside the cluster by name is reported as a candidate only:
it counts as connected after its query API has answered.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from app.config import Settings
from app.integrations.kubernetes.client import KubernetesClient
from app.engine.topology.discovery import resolve
from app.integrations.kubernetes.models import Deployment, Node, Pod, Service
from app.integrations.status import IntegrationError
from app.integrations.traces.jaeger import JaegerTraceSource
from app.integrations.traces.matcher import match_services
from app.integrations.traces.models import TraceBatch

# Name fragments of trace backends and collectors, as they appear in Service names.
TRACING_NAMES = {"jaeger": "Jaeger", "tempo": "Tempo", "zipkin": "Zipkin", "otel-collector": "OpenTelemetry Collector",
                 "opentelemetry-collector": "OpenTelemetry Collector"}


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


class CheckStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    OK = "ok"
    WARNING = "warning"
    """Found, but incomplete or not verified."""
    MISSING = "missing"
    FAILED = "failed"
    """Could not be checked."""
    SKIPPED = "skipped"
    """Not run because a check it depends on did not succeed."""


class TraceState(str, Enum):
    PRODUCING = "producing"
    """Spans from this service arrived within the lookback window."""
    STALE = "stale"
    """The trace backend knows the service, but no span of it arrived within the window."""
    NOT_SEEN = "not_seen"
    """The trace backend has no service with a matching name."""
    UNKNOWN = "unknown"
    """Traces could not be read."""


@dataclass
class CheckResult:
    status: CheckStatus
    detail: str
    items: list[str] = field(default_factory=list)
    usable: bool = True
    """False when something was found but cannot be used yet, so checks that need it are skipped."""
    facts: dict = field(default_factory=dict)
    """Counts behind the detail text, for the page to draw. A fact that was not read is absent, never 0."""


@dataclass
class Context:
    """What earlier checks read, for later checks to use."""

    settings: Settings
    open_cluster: Callable[[], KubernetesClient]
    open_traces: Callable[[], JaegerTraceSource]
    kube: KubernetesClient | None = None
    nodes: list[Node] = field(default_factory=list)
    pods: list[Pod] = field(default_factory=list)
    services: list[Service] = field(default_factory=list)
    deployments: list[Deployment] = field(default_factory=list)
    applications: dict[str, list[Service]] = field(default_factory=dict)
    trace_services: list[str] | None = None
    batch: TraceBatch | None = None


def check_cluster(ctx: Context) -> CheckResult:
    ctx.kube = ctx.open_cluster()
    nodes = ctx.nodes = ctx.kube.list_nodes()
    workers = [n for n in nodes if not n.control_plane]
    not_ready = [n.name for n in nodes if n.ready is False]
    detail = f"{_count(len(nodes), 'node')} ({_count(len(workers), 'worker')})"
    facts = {"nodes": len(nodes), "workers": len(workers), "notReady": len(not_ready)}
    if not_ready:
        return CheckResult(CheckStatus.WARNING, f"{detail}, not ready: {', '.join(not_ready)}", facts=facts)
    return CheckResult(CheckStatus.OK, detail, facts=facts)


def check_access(ctx: Context) -> CheckResult:
    missing = ctx.kube.missing_permissions()
    if missing:
        return CheckResult(CheckStatus.FAILED, "the credential may not read: " + ", ".join(missing), missing)
    uid = ctx.kube.cluster_uid()
    return CheckResult(CheckStatus.OK, f"read access confirmed · cluster {uid[:8]}", facts={"clusterUid": uid})


def find_applications(services: list[Service], deployments: list[Deployment], system_namespaces: frozenset[str]) -> dict[str, list[Service]]:
    """An application is a namespace outside the system ones with a Deployment and a Service that selects pods."""
    with_deployments = {d.namespace for d in deployments}
    by_namespace: dict[str, list[Service]] = defaultdict(list)
    for service in services:
        if service.selector and service.namespace in with_deployments and service.namespace not in system_namespaces:
            by_namespace[service.namespace].append(service)
    return dict(sorted(by_namespace.items()))


def check_applications(ctx: Context) -> CheckResult:
    ctx.services = ctx.kube.list_services()
    ctx.deployments = ctx.kube.list_deployments()
    ctx.pods = ctx.kube.list_pods()
    ctx.applications = find_applications(ctx.services, ctx.deployments, ctx.settings.system_namespaces)
    if not ctx.applications:
        return CheckResult(CheckStatus.MISSING, "no namespace has both a Deployment and a Service with a selector")
    items = [f"{namespace} · {_count(len(services), 'service')}" for namespace, services in ctx.applications.items()]
    facts = {"applications": len(ctx.applications), "services": sum(len(s) for s in ctx.applications.values())}
    return CheckResult(CheckStatus.OK, _count(len(ctx.applications), "application"), items, facts=facts)


def _tracing_in_cluster(ctx: Context) -> list[str]:
    found = []
    for service in ctx.services:
        kind = next((label for key, label in TRACING_NAMES.items() if key in service.name.lower()), None)
        if kind:
            found.append(f"{kind}: {service.namespace}/{service.name}")
        elif service.name == "istiod":
            found.append(f"Istio service mesh: {service.namespace}")
    found += [f"OpenTelemetry Operator: {d.namespace}/{d.name}" for d in ctx.deployments if "opentelemetry-operator" in d.name]
    return sorted(set(found))


def check_tracing(ctx: Context) -> CheckResult:
    in_cluster = [f"{item} (in cluster, not checked from here)" for item in _tracing_in_cluster(ctx)]
    url = ctx.settings.jaeger_url
    try:
        with ctx.open_traces() as source:
            ctx.trace_services = source.list_services()
    except IntegrationError as error:
        if in_cluster:
            return CheckResult(CheckStatus.WARNING, f"found in the cluster, but {url}: {error.message}; set JAEGER_URL to one of these",
                               in_cluster, usable=False)
        return CheckResult(CheckStatus.MISSING, f"no trace service found ({url}: {error.message})")
    return CheckResult(CheckStatus.OK, f"Jaeger at {url} answers · {_count(len(ctx.trace_services), 'service')} recorded", in_cluster,
                       facts={"recordedServices": len(ctx.trace_services)})


def check_traces(ctx: Context) -> CheckResult:
    s = ctx.settings
    with ctx.open_traces() as source:
        ctx.batch = source.read_traces(s.trace_lookback_seconds, s.trace_max_services, s.trace_per_service)
    minutes = s.trace_lookback_seconds // 60
    if not ctx.batch.traces:
        return CheckResult(CheckStatus.WARNING, f"No traces in the last {minutes} minutes. Send traffic to the application.",
                           facts={"traces": 0, "lookbackMinutes": minutes})
    services = {span.service for trace in ctx.batch.traces for span in trace.spans}
    facts = {"traces": len(ctx.batch.traces), "tracedServices": len(services), "lookbackMinutes": minutes}
    detail = f"{_count(len(ctx.batch.traces), 'trace')} from {_count(len(services), 'service')} in the last {minutes} minutes"
    if ctx.batch.skipped_services:
        return CheckResult(CheckStatus.WARNING, f"{detail}; {_count(len(ctx.batch.skipped_services), 'service')} not read (limit)", facts=facts)
    return CheckResult(CheckStatus.OK, detail, facts=facts)


# (id, title, check, ids of the checks it needs)
CHECKS: list[tuple[str, str, Callable[[Context], CheckResult], tuple[str, ...]]] = [
    ("cluster", "Cluster", check_cluster, ()),
    ("access", "Read access", check_access, ("cluster",)),
    ("applications", "Applications", check_applications, ("cluster",)),
    ("tracing", "Tracing service", check_tracing, ()),
    ("traces", "Trace data", check_traces, ("tracing",)),
]


def workers(ctx: Context) -> list[dict]:
    """The workers, and any control-plane node that runs a pod of an application (a single-node cluster)."""
    used = {p.node for p in ctx.pods if p.namespace in ctx.applications}
    return [{"name": n.name, "ready": n.ready} for n in ctx.nodes if not n.control_plane or n.name in used]


def describe_applications(ctx: Context) -> list[dict]:
    """For each application, each Service's trace state and its pods."""
    matches = match_services(ctx.trace_services or [], [s for services in ctx.applications.values() for s in services])
    recent = {span.service for trace in ctx.batch.traces for span in trace.spans} if ctx.batch else None
    result = []
    for namespace, services in ctx.applications.items():
        placed = {s.service: s.pods for s in resolve(namespace, services, ctx.pods, [], ctx.deployments, ctx.nodes).services}
        rows = []
        for service in sorted(services, key=lambda s: s.name):
            name = matches[(namespace, service.name)]
            if recent is None:
                state = TraceState.UNKNOWN
            elif name is None:
                state = TraceState.NOT_SEEN
            else:
                state = TraceState.PRODUCING if name in recent else TraceState.STALE
            rows.append({"service": service.name, "traceService": name, "state": state.value,
                         "pods": [{"node": p.node, "ready": p.ready} for p in placed[service.name]]})
        producing = sum(row["state"] == TraceState.PRODUCING for row in rows)
        result.append({"namespace": namespace, "services": rows, "producing": producing})
    return result

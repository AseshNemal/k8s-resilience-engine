"""Trace data in the engine's own format, independent of the trace backend."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Span:
    trace_id: str
    span_id: str
    parent_id: str | None
    """The ``CHILD_OF`` parent; ``None`` for a root span."""
    service: str
    operation: str
    kind: str | None
    """OpenTelemetry span kind (``server``, ``client``, ``producer``, ``consumer``, ``internal``) if reported."""
    start_us: int | None
    duration_us: int | None
    error: bool
    tags: dict[str, str] = field(default_factory=dict)
    pod_uid: str | None = None
    """The reporting pod (resource ``k8s.pod.uid``), when the span says; used to attribute mesh proxy spans."""
    pod_name: str | None = None
    """Resource ``k8s.pod.name``, else ``host.name`` (a pod's host name is its name)."""


@dataclass(frozen=True)
class Trace:
    trace_id: str
    spans: tuple[Span, ...]


@dataclass(frozen=True)
class TraceBatch:
    """The traces of one bounded read, with what the bounds left out."""

    traces: tuple[Trace, ...]
    services: tuple[str, ...]
    """Services the backend reported, after excluding the backend's own."""
    skipped_services: tuple[str, ...]
    """Services not read because of the service limit."""

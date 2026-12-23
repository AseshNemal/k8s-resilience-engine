"""Runtime settings, read once from the environment.

Every address the backend contacts comes from here, never from a request.
"""

import os
from dataclasses import dataclass

DEFAULT_SYSTEM_NAMESPACES = (
    "kube-system,kube-public,kube-node-lease,local-path-storage,istio-system,linkerd,resilience-tracing,observability,resilience-engine,resilience-v2"
)


def _int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    return int(value) if value else default


def _float(name: str, default: float) -> float:
    value = os.environ.get(name, "").strip()
    return float(value) if value else default


@dataclass(frozen=True)
class Settings:
    kubeconfig: str
    """One kubeconfig file. Only the first entry of a ``KUBECONFIG`` list is used."""

    kube_loopback_host: str | None
    """Replaces a loopback API server host (127.0.0.1, localhost) when the backend runs in a container."""

    jaeger_url: str
    request_timeout: float
    trace_max_services: int
    trace_per_service: int
    trace_lookback_seconds: int
    system_namespaces: frozenset[str]
    """Namespaces never treated as an application: Kubernetes, mesh and this tool's own."""
    workflow_required_share: float = 1.0
    """Frequency Classification: a service in at least this share of a workflow's requests is a required candidate."""
    workflow_min_requests: int = 5
    """An observed workflow with fewer traced requests is shown but cannot be saved."""
    workflows_file: str = "~/.resilience-v2/workflows.json"
    """Where declared workflows are kept: the data volume in the extension."""
    experiments_file: str = "~/.resilience-v2/experiments.json"
    """Validation experiments, with what the cluster held before a change: Reset needs it after a restart."""
    prediction_max_scenarios: int = 5000
    """Failure prediction checks every set of 1, 2, … failed workers while the total stays within this."""
    tracing_state_file: str = "~/.resilience-v2/tracing.json"
    """The trace switch's record per cluster: consent, the traced application and the kinds it added."""
    tracing_otlp_endpoint: str = "host.docker.internal:4327"
    """Where the in-cluster collector sends spans: the extension's Jaeger (OTLP gRPC) as pods reach it."""
    tracing_idle_seconds: float = 1800.0
    """Tracing turns itself off after this long with no watching, sending or exploring."""
    worker_agent_socket: str | None = None
    """The worker agent, which stops and starts the cluster's worker containers. Unset: that is not offered."""
    allow_settings_writes: bool = False
    """Routes that change state (save or forget the credential, restart) answer only when this is set:
    in the extension, whose only listener is the Docker Desktop socket. Never on a TCP port."""

    @classmethod
    def from_env(cls) -> "Settings":
        kubeconfig = (os.environ.get("KUBECONFIG") or "~/.kube/config").split(os.pathsep)[0]
        return cls(
            kubeconfig=os.path.expanduser(kubeconfig),
            kube_loopback_host=os.environ.get("KUBE_LOOPBACK_HOST", "").strip() or None,
            jaeger_url=(os.environ.get("JAEGER_URL", "").strip() or "http://localhost:16686").rstrip("/"),
            request_timeout=_float("REQUEST_TIMEOUT_SECONDS", 8.0),
            trace_max_services=_int("TRACE_MAX_SERVICES", 50),
            trace_per_service=_int("TRACE_PER_SERVICE", 200),
            trace_lookback_seconds=_int("TRACE_LOOKBACK_SECONDS", 3600),
            system_namespaces=frozenset(
                name.strip()
                for name in (os.environ.get("SYSTEM_NAMESPACES") or DEFAULT_SYSTEM_NAMESPACES).split(",")
                if name.strip()
            ),
            workflow_required_share=_float("WORKFLOW_REQUIRED_SHARE", 1.0),
            workflow_min_requests=_int("WORKFLOW_MIN_REQUESTS", 5),
            workflows_file=os.path.expanduser(os.environ.get("WORKFLOWS_FILE", "").strip() or "~/.resilience-v2/workflows.json"),
            experiments_file=os.path.expanduser(os.environ.get("EXPERIMENTS_FILE", "").strip() or "~/.resilience-v2/experiments.json"),
            prediction_max_scenarios=_int("PREDICTION_MAX_SCENARIOS", 5000),
            tracing_state_file=os.path.expanduser(os.environ.get("TRACING_STATE_FILE", "").strip() or "~/.resilience-v2/tracing.json"),
            tracing_otlp_endpoint=os.environ.get("TRACING_OTLP_ENDPOINT", "").strip() or "host.docker.internal:4327",
            tracing_idle_seconds=_float("TRACING_IDLE_SECONDS", 1800.0),
            worker_agent_socket=os.environ.get("WORKER_AGENT_SOCKET", "").strip() or None,
            allow_settings_writes=os.environ.get("ALLOW_SETTINGS_WRITES") == "1",
        )

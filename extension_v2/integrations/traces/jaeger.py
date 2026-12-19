"""Read traces from a Jaeger query service through its stable API v3 (port 16686). Read-only.

API v3 is answered by Jaeger 1 (1.50 and later) and Jaeger 2; the older ``/api/traces`` is gone in
recent Jaeger 2 releases.
"""

from datetime import datetime, timedelta, timezone
import httpx

from extension_v2.integrations.status import ErrorCode, IntegrationError
from extension_v2.integrations.traces.models import Trace, TraceBatch
from extension_v2.integrations.traces.normalize import traces_from_otlp

# Jaeger records its own query requests as traces; they are not application activity.
OWN_SERVICES = frozenset({"jaeger", "jaeger-query", "jaeger-all-in-one"})
SERVICES_PATH = "/api/v3/services"
TRACES_PATH = "/api/v3/traces"


class JaegerTraceSource:
    def __init__(self, base_url: str, timeout: float, *, transport: httpx.BaseTransport | None = None) -> None:
        self._http = httpx.Client(
            base_url=base_url, timeout=timeout, transport=transport, trust_env=False, follow_redirects=False
        )

    def __enter__(self) -> "JaegerTraceSource":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str, params: dict | None = None) -> dict | None:
        """The JSON answer, or ``None`` for Jaeger 2's 404 "no traces found"."""
        try:
            response = self._http.get(path, params=params)
        except httpx.TransportError as error:
            raise IntegrationError(
                ErrorCode.TRACES_UNREACHABLE, f"the trace service cannot be reached ({type(error).__name__})"
            ) from None
        if response.status_code == 404 and path.startswith(TRACES_PATH):
            return None
        if not response.is_success:
            raise IntegrationError(ErrorCode.TRACES_API_ERROR, f"the trace service answered HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise IntegrationError(ErrorCode.TRACES_API_ERROR, "the trace service answered with invalid JSON")
        return data

    def list_services(self) -> list[str]:
        names = (self._get(SERVICES_PATH) or {}).get("services") or []
        return sorted(str(name) for name in names if str(name).lower() not in OWN_SERVICES)

    def read_trace(self, trace_id: str) -> Trace | None:
        """One trace by its ID, or ``None`` while Jaeger has no span of it."""
        answer = self._get(f"{TRACES_PATH}/{trace_id}") or {}
        found = traces_from_otlp(answer.get("result") or {})
        return next((t for t in found if t.trace_id.lower() == trace_id.lower()), None)

    def read_traces(self, lookback_seconds: int, max_services: int, per_service: int) -> TraceBatch:
        services = self.list_services()
        read, skipped = services[:max_services], services[max_services:]
        end = datetime.now(timezone.utc)
        window = {
            "query.start_time_min": (end - timedelta(seconds=lookback_seconds)).isoformat(timespec="seconds"),
            "query.start_time_max": end.isoformat(timespec="seconds"),
            "query.search_depth": per_service,
        }
        traces: dict[str, Trace] = {}
        for service in read:
            answer = self._get(TRACES_PATH, {"query.service_name": service, **window}) or {}
            for trace in traces_from_otlp(answer.get("result") or {}):
                traces.setdefault(trace.trace_id, trace)
        return TraceBatch(traces=tuple(traces.values()), services=tuple(services), skipped_services=tuple(skipped))

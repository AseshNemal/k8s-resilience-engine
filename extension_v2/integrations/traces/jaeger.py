"""Read traces from a Jaeger query service (HTTP API, default port 16686). Read-only."""

import time
from typing import Any

import httpx

from extension_v2.integrations.status import ErrorCode, IntegrationError
from extension_v2.integrations.traces.models import Trace, TraceBatch
from extension_v2.integrations.traces.normalize import trace_from_jaeger

# Jaeger records its own query requests as traces; they are not application activity.
OWN_SERVICES = frozenset({"jaeger", "jaeger-query", "jaeger-all-in-one"})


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

    def _data(self, path: str, params: dict | None = None) -> list[Any]:
        try:
            response = self._http.get(path, params=params)
        except httpx.TransportError as error:
            raise IntegrationError(
                ErrorCode.TRACES_UNREACHABLE, f"the trace service cannot be reached ({type(error).__name__})"
            ) from None
        if not response.is_success:
            raise IntegrationError(ErrorCode.TRACES_API_ERROR, f"the trace service answered HTTP {response.status_code}")
        try:
            data = response.json().get("data")
        except (ValueError, AttributeError):
            raise IntegrationError(ErrorCode.TRACES_API_ERROR, "the trace service answered with invalid JSON") from None
        # Jaeger answers "data": null when there is nothing to report.
        if data is None:
            return []
        if not isinstance(data, list):
            raise IntegrationError(ErrorCode.TRACES_API_ERROR, f"unexpected answer for {path}")
        return data

    def list_services(self) -> list[str]:
        return sorted(str(name) for name in self._data("/api/services") if str(name).lower() not in OWN_SERVICES)

    def read_traces(self, lookback_seconds: int, max_services: int, per_service: int) -> TraceBatch:
        services = self.list_services()
        read, skipped = services[:max_services], services[max_services:]
        # The HTTP API ignores "lookback" (only the UI reads it), so the window is sent as start and end.
        end_us = time.time_ns() // 1000
        window = {"start": end_us - lookback_seconds * 1_000_000, "end": end_us, "limit": per_service}
        traces: dict[str, Trace] = {}
        for service in read:
            for raw in self._data("/api/traces", {"service": service, **window}):
                if isinstance(raw, dict) and raw.get("traceID") and raw["traceID"] not in traces:
                    traces[raw["traceID"]] = trace_from_jaeger(raw)
        return TraceBatch(traces=tuple(traces.values()), services=tuple(services), skipped_services=tuple(skipped))

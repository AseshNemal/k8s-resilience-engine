"""The interface every trace backend implements. The engine depends on this, not on a backend."""

from typing import Protocol

from extension_v2.integrations.traces.models import TraceBatch


class TraceSource(Protocol):
    def list_services(self) -> list[str]:
        """Service names the backend has recorded spans for."""
        ...

    def read_traces(self, lookback_seconds: int, max_services: int, per_service: int) -> TraceBatch:
        """Distinct traces started within the lookback, read service by service within the limits."""
        ...

"""Service Survival: a Service survives while at least one ready replica remains.

``down`` means the failure took its last ready replica; ``degraded`` means it lost some and kept some;
``down-before`` means it had no ready replica before the failure, so the failure is not its cause.
"""

from dataclasses import dataclass

from extension_v2.engine.prediction.node_failure_simulator import ReplicaState


@dataclass(frozen=True)
class ServiceOutcome:
    service: str
    state: str
    """``available``, ``degraded``, ``down`` or ``down-before``."""
    lost: tuple[str, ...]


def calculate_service_survival(states: tuple[ReplicaState, ...]) -> tuple[ServiceOutcome, ...]:
    def state(s: ReplicaState) -> str:
        if not s.ready:
            return "down-before"
        if not s.surviving:
            return "down"
        return "degraded" if s.lost else "available"

    return tuple(ServiceOutcome(s.service, state(s), s.lost) for s in states)

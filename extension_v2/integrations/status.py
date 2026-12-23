"""Connection states and the error every integration raises.

A failed read is reported with a code and a state, never replaced by a default answer.
Messages carry no credential, kubeconfig content or file path.
"""

from enum import Enum


class ConnectionState(str, Enum):
    CONNECTED = "CONNECTED"
    UNAVAILABLE = "UNAVAILABLE"
    """Not configured, not reachable, or answered with an error."""
    UNAUTHORIZED = "UNAUTHORIZED"
    """Reached, but the credential was rejected or lacks a required permission."""
    NO_DATA = "NO_DATA"
    """Reached and readable, but holds nothing to use yet."""


class ErrorCode(str, Enum):
    KUBECONFIG_MISSING = "KUBECONFIG_MISSING"
    KUBECONFIG_INVALID = "KUBECONFIG_INVALID"
    CLUSTER_UNREACHABLE = "CLUSTER_UNREACHABLE"
    CLUSTER_UNAUTHORIZED = "CLUSTER_UNAUTHORIZED"
    CLUSTER_FORBIDDEN = "CLUSTER_FORBIDDEN"
    CLUSTER_API_ERROR = "CLUSTER_API_ERROR"
    TRACES_UNREACHABLE = "TRACES_UNREACHABLE"
    TRACES_API_ERROR = "TRACES_API_ERROR"
    WORKERS_UNREACHABLE = "WORKERS_UNREACHABLE"


_STATE = {
    ErrorCode.CLUSTER_UNAUTHORIZED: ConnectionState.UNAUTHORIZED,
    ErrorCode.CLUSTER_FORBIDDEN: ConnectionState.UNAUTHORIZED,
}


class IntegrationError(Exception):
    """An external system could not be read. ``message`` is safe to show to the user."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    @property
    def state(self) -> ConnectionState:
        return _STATE.get(self.code, ConnectionState.UNAVAILABLE)

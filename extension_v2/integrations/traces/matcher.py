"""Link trace service names to Kubernetes Services.

A trace service matches a Kubernetes Service when its name equals the Service name, or the Service name
followed by ``.<namespace>`` (the form Istio sidecars report), ignoring case. Nothing else matches: a
service with another name is reported as unmatched, not guessed. A bare name cannot tell namespaces apart,
so it matches a Service of that name in every namespace.
"""

from extension_v2.integrations.kubernetes.models import Service


def match_services(trace_services: list[str], services: list[Service]) -> dict[tuple[str, str], str | None]:
    """For each ``(namespace, name)`` Service, the matching trace service name, or ``None``."""
    by_name = {name.lower(): name for name in trace_services}
    result: dict[tuple[str, str], str | None] = {}
    for service in services:
        candidates = (f"{service.name}.{service.namespace}".lower(), service.name.lower())
        result[(service.namespace, service.name)] = next((by_name[c] for c in candidates if c in by_name), None)
    return result

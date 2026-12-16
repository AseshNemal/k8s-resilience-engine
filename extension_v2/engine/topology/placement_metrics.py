"""Replica Concentration Analysis: how a Service's ready replicas are spread over worker nodes.

Input: one Service's placement. Output: ready replicas per node and a finding: ``single`` (one ready
replica), ``concentrated`` (several, all on one node), ``spread`` or ``none`` (no ready replica). A node
failure takes a single or concentrated Service down. Pods on control-plane nodes count like any other:
whether the control plane takes workloads is the cluster's decision, read from where pods actually run.
"""

from collections import Counter

from extension_v2.engine.topology.discovery import ServicePlacement


def ready_per_node(placement: ServicePlacement) -> dict[str, int]:
    return dict(Counter(p.node for p in placement.pods if p.ready and p.node))


def concentration(placement: ServicePlacement) -> str:
    per_node = ready_per_node(placement)
    ready = sum(per_node.values())
    if ready == 0:
        return "none"
    if ready == 1:
        return "single"
    return "concentrated" if len(per_node) == 1 else "spread"

"""Node-Failure Simulation: remove every pod on the failed worker nodes from one application's placement.

Input: the resolved topology and a set of failed nodes. Output, per Service: its ready pods before the
failure, the ready pods lost with the nodes and the ready pods left. Only ready pods count: a pod that is
not ready serves nothing before the failure either. The topology is read, never changed.
"""

from collections.abc import Collection
from dataclasses import dataclass

from extension_v2.engine.topology.discovery import Topology


@dataclass(frozen=True)
class ReplicaState:
    service: str
    ready: tuple[str, ...]
    lost: tuple[str, ...]
    surviving: tuple[str, ...]


def simulate_node_failure(topology: Topology, failed: Collection[str]) -> tuple[ReplicaState, ...]:
    states = []
    for s in topology.services:
        ready = tuple(p.name for p in s.pods if p.ready)
        lost = tuple(p.name for p in s.pods if p.ready and p.node in failed)
        states.append(ReplicaState(s.service, ready, lost, tuple(n for n in ready if n not in lost)))
    return tuple(states)

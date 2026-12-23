"""The mapping as a list of steps, one per algorithm, in the order they run.

Each step carries only what its algorithm returned, translated into four kinds of graph change: ``items``
(workflow, service, pod, node), ``links`` (uses, calls, selects, runs-on), ``labels`` (a finding on an item
or link, with its reason) and nothing else. The page applies the steps in order and adds by ``id``, so an
algorithm that keeps its output format can change without touching the page. A step whose input is missing
is ``blocked``, never empty: an unknown result is not a zero.
"""

from collections.abc import Sequence

from extension_v2.engine.topology.discovery import Topology
from extension_v2.engine.topology.placement_metrics import concentration, ready_per_node
from extension_v2.engine.workflow_discovery.model import Workflow
from extension_v2.engine.workflow_discovery.service import Discovery

FORMAT = 1
"""Raised when a step's shape changes, so a page built for another format can say so instead of drawing it."""

ORDER = ("Saved workflows", "Root-Span Grouping", "Frequency Classification", "Call-Graph Extraction",
         "Selector-Based Service Resolution", "Replica Concentration Analysis")

FINDINGS = {
    "single": ("single point", "warn", "One ready replica: losing its node stops this service"),
    "concentrated": ("single point", "warn", "All ready replicas share one node: losing it stops this service"),
    "spread": ("spread", "good", "Ready replicas run on more than one node"),
    "none": ("down", "bad", "No ready replica"),
}


def _count(n: int, name: str) -> str:
    return f"{n} {name}{'' if n == 1 else 's'}"


def _step(name: str, kind: str = "algorithm", **parts) -> dict:
    return {"algorithm": name, "kind": kind, "status": "done", "input": "", "output": "", "explain": [],
            "items": [], "links": [], "labels": [], **parts}


def _not_run(name: str, error: dict | None, needs: str | None) -> dict:
    if error:
        return _step(name, status="failed", error=error)
    return _step(name, status="blocked", needs=needs)


def workflow_id(entry_service: str, operation: str) -> str:
    return f"workflow:{entry_service} {operation}"


def _uses(workflow: str, service: str) -> str:
    return f"uses:{workflow}>{service}"


def _saved(namespace: str, saved: Sequence[Workflow]) -> dict:
    step = _step("Saved workflows", kind="record", input=_count(len(saved), "saved workflow"))
    for w in saved:
        evidence = w.evidence or {}
        wid = workflow_id(evidence["entryService"], evidence["operation"]) if w.source == "observed" and evidence \
            else f"workflow:saved:{w.id}"
        step["items"].append({"id": wid, "kind": "workflow", "name": w.name,
                              "attrs": {"source": w.source, "savedAt": w.saved_at}})
        for s in w.services:
            step["items"].append({"id": f"service:{s.service}", "kind": "service", "name": s.service, "attrs": {}})
            step["links"].append({"id": _uses(wid, s.service), "kind": "uses", "from": wid, "to": f"service:{s.service}"})
            basis = "declared" if w.source == "declared" else "saved candidate"
            step["labels"].append({"target": _uses(wid, s.service), "key": "role", "value": f"{s.role} ({basis})",
                                   "tone": "info", "why": f"{s.service} is {s.role} for {w.name}, {basis}"})
    step["output"] = _count(len(saved), "workflow") + f" in {namespace}"
    return step


def _grouping(namespace: str, traces: int, discovery: Discovery) -> dict:
    found = [w for w in discovery.workflows if w.namespace == namespace]
    step = _step("Root-Span Grouping", input=_count(traces, "trace"), output=_count(len(found), "workflow"))
    for w in found:
        step["items"].append({"id": workflow_id(w.entry_service, w.operation), "kind": "workflow", "name": w.operation,
                              "attrs": {"source": "observed", "entryService": w.entry_service,
                                        "requests": w.requests, "enough": w.enough}})
        step["explain"].append(f"{w.operation}: {_count(w.requests, 'request')} entered at {w.entry_service}"
                               + ("" if w.enough else ", too few to trust"))
    other = len(discovery.workflows) - len(found)
    if other:
        step["explain"].append(f"{_count(other, 'workflow')} in other applications not shown")
    step["explain"] += [f"{u.trace_service} {u.operation}: not linked to one application" for u in discovery.unlinked]
    return step


def _classification(namespace: str, discovery: Discovery, required_share: float) -> dict:
    found = [w for w in discovery.workflows if w.namespace == namespace]
    step = _step("Frequency Classification", input=_count(len(found), "workflow"))
    roles = 0
    for w in found:
        wid = workflow_id(w.entry_service, w.operation)
        for o in w.services:
            e = o.evidence
            step["items"].append({"id": f"service:{o.service}", "kind": "service", "name": o.service, "attrs": {}})
            step["links"].append({"id": _uses(wid, o.service), "kind": "uses", "from": wid, "to": f"service:{o.service}",
                                  "attrs": {"requests": e.requests, "share": e.share, "errors": e.errors}})
            step["labels"].append({"target": _uses(wid, o.service), "key": "role", "value": f"{e.role} (candidate)",
                                   "tone": "info", "why": f"{o.service} took part in {e.requests} of {w.requests} "
                                   f"requests ({e.share:.0%}; required from {required_share:.0%}), {_count(e.errors, 'error')}"})
            roles += 1
        step["explain"] += [f"{w.operation}: {s} took part but matches no Service" for s in w.unlinked]
    step["output"] = _count(roles, "candidate role")
    step["explain"].insert(0, "Roles come from how often a service takes part: candidates, not validated")
    return step


def _calls(namespace: str, discovery: Discovery) -> dict:
    found = [w for w in discovery.workflows if w.namespace == namespace]
    step = _step("Call-Graph Extraction", input=_count(len(found), "workflow"))
    edges = {}
    for w in found:
        for caller, callee, requests in w.calls:
            edges[(caller, callee)] = edges.get((caller, callee), 0) + requests
    for (caller, callee), requests in sorted(edges.items()):
        step["links"].append({"id": f"calls:{caller}>{callee}", "kind": "calls", "from": f"service:{caller}",
                              "to": f"service:{callee}", "attrs": {"requests": requests}})
        step["explain"].append(f"{caller} → {callee}: {_count(requests, 'request')}")
    step["output"] = _count(len(edges), "call")
    return step


def _resolution(topology: Topology) -> dict:
    pods = {p.name: p for s in topology.services for p in s.pods}
    nodes = [n for n in topology.nodes if not n.control_plane or any(p.node == n.name for p in pods.values())]
    step = _step("Selector-Based Service Resolution", input=_count(len(topology.services), "Service"),
                 output=f"{_count(len(pods), 'pod')} · {_count(len(nodes), 'node')}", explain=list(topology.unresolved))
    step["items"] += [{"id": f"node:{n.name}", "kind": "node", "name": n.name,
                       "attrs": {"ready": n.ready, "controlPlane": n.control_plane, "zone": n.zone}} for n in nodes]
    step["items"] += [{"id": f"service:{s.service}", "kind": "service", "name": s.service, "attrs": {}}
                      for s in topology.services]
    for p in pods.values():
        step["items"].append({"id": f"pod:{p.name}", "kind": "pod", "name": p.name,
                              "attrs": {"ready": p.ready, "phase": p.phase, "workload": p.workload, "node": p.node}})
        if p.node:
            step["links"].append({"id": f"runs-on:{p.name}", "kind": "runs-on", "from": f"pod:{p.name}", "to": f"node:{p.node}"})
    for s in topology.services:
        step["links"] += [{"id": f"selects:{s.service}>{p.name}", "kind": "selects", "from": f"service:{s.service}",
                           "to": f"pod:{p.name}"} for p in s.pods]
    return step


def _concentration(topology: Topology) -> dict:
    step = _step("Replica Concentration Analysis", input=_count(len(topology.services), "Service"))
    risky = 0
    for s in topology.services:
        finding = concentration(s)
        value, tone, why = FINDINGS[finding]
        per_node = ready_per_node(s)
        ready = sum(per_node.values())
        risky += finding != "spread"
        step["labels"] += [
            {"target": f"service:{s.service}", "key": "placement", "tone": tone, "why": why,
             "value": f"{ready}/{len(s.pods)} ready · {_count(len(per_node), 'node')}"},
            {"target": f"service:{s.service}", "key": "concentration", "value": value, "tone": tone, "why": why},
        ]
    step["output"] = f"{risky} of {_count(len(topology.services), 'Service')} not spread"
    return step


def mapping_steps(namespace: str, *, saved: Sequence[Workflow], traces: int | None, discovery: Discovery | None,
                  discovery_error: dict | None, required_share: float, topology: Topology | None,
                  topology_error: dict | None) -> list[dict]:
    """``traces`` and ``discovery`` are ``None`` when traces could not be read (``discovery_error`` says why);
    ``topology`` likewise. The other half still runs, so the deployment map shows without traces."""
    steps = [_saved(namespace, saved)]
    if discovery is None:
        steps.append(_not_run("Root-Span Grouping", discovery_error, None))
        steps += [_not_run(n, None, "Root-Span Grouping") for n in ORDER[2:4]]
    else:
        steps += [_grouping(namespace, traces or 0, discovery), _classification(namespace, discovery, required_share),
                  _calls(namespace, discovery)]
    if topology is None:
        steps += [_not_run(ORDER[4], topology_error, None), _not_run(ORDER[5], None, ORDER[4])]
    else:
        steps += [_resolution(topology), _concentration(topology)]
    return steps

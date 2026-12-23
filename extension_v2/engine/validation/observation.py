"""Predicted versus Observed: a worker failure the user causes, compared with the prediction fixed before it.

A trial is one record: the prediction per worker and the ready replicas per Service at the start, then one
sample after another. The states run ``watching`` → ``down`` (a watched worker is no longer Ready) →
``returning`` (it is Ready again) → ``recovered`` (every Service has the replicas it started with).

Service readiness is observed. Workflow outcomes are not: they follow from the observed Services by the
Workflow Survival rule, and are named as such. A sample that could not be read is unknown, never down.
Kubernetes marks a stopped worker NotReady only after its grace period (about 40 s), and its pods after
that, so a comparison counts only once every pod of the failed worker was seen not ready (``settled``).
"""

from collections.abc import Sequence
from dataclasses import replace

from extension_v2.engine.prediction.service import predict
from extension_v2.engine.prediction.service_survival import ServiceOutcome
from extension_v2.engine.prediction.workflow_survival import calculate_workflow_survival, workflow_basis
from extension_v2.engine.topology.discovery import Topology
from extension_v2.engine.workflow_discovery.model import Workflow

ACTIVE = ("watching", "down", "returning")
EXPIRES_SECONDS = 2 * 3600
RETURN_SECONDS = 300
"""How long the Services may take to recover once the worker is back."""
MAX_SEGMENTS = 2000


def ready_replicas(topology: Topology) -> dict[str, int]:
    return {s.service: sum(1 for p in s.pods if p.ready) for s in topology.services}


def predict_each_worker(topology: Topology, workflows: Sequence[Workflow]) -> dict[str, dict]:
    """Stage 4's prediction for every single worker, as plain data."""
    result = predict(topology, workflows, 0)  # budget 0: single failures only
    names = {b.workflow.id: b.workflow.name for b in result.workflows}
    return {sc.failed[0]: {
        "services": {o.service: o.state for o in sc.services},
        "failedWorkflows": [names[o.workflow_id] for o in sc.workflows if not o.survives],
        "assessedWorkflows": len(sc.workflows),
    } for sc in result.scenarios}


def new_trial(trial_id: str, phase: str, worker: str, topology: Topology, workflows: Sequence[Workflow], now: float) -> dict:
    """``phase`` is ``before`` or ``after`` the change; ``worker`` is the one the user means to stop."""
    predicted = predict_each_worker(topology, workflows)
    return {
        "id": trial_id, "phase": phase, "state": "watching", "worker": worker, "startedAt": now, "endedAt": None,
        "predicted": predicted, "baseline": ready_replicas(topology),
        "watched": [n.name for n in topology.nodes if n.name in predicted and n.ready],
        "placed": {n: sorted({p.name for s in topology.services for p in s.pods if p.node == n and p.ready}) for n in predicted},
        "workflows": [replace(w, evidence=None).to_dict() for w in workflows],
        "failed": None, "multiple": False, "settled": False, "downAt": None, "returnedAt": None, "least": {},
        "segments": [], "unreadable": None,
    }


def _extend(trial: dict, now: float, value: dict) -> None:
    """Samples that say the same thing are one segment, so a long quiet watch stays small."""
    segments, at = trial["segments"], round(now - trial["startedAt"], 1)
    if segments:
        last = segments[-1]
        last["to"] = at
        if {k: v for k, v in last.items() if k not in ("from", "to")} == value:
            return
    segments.append({"from": at, "to": at, **value})
    del segments[:-MAX_SEGMENTS]


def unreadable(trial: dict, now: float, reason: str) -> None:
    trial["unreadable"] = reason
    _extend(trial, now, {"unknown": True})
    _expire(trial, now)


def _expire(trial: dict, now: float) -> None:
    if trial["state"] in ACTIVE and now - trial["startedAt"] > EXPIRES_SECONDS:
        trial.update(state="expired", endedAt=now)


def advance(trial: dict, topology: Topology, now: float) -> None:
    """Record one sample and move the trial on."""
    trial["unreadable"] = None
    ready = ready_replicas(topology)
    nodes = {n.name: n.ready for n in topology.nodes if n.name in trial["watched"]}
    ready = {s: ready.get(s, 0) for s in trial["baseline"]}
    _extend(trial, now, {"nodes": nodes, "ready": ready})
    # A worker missing from the list was removed from the cluster: down as well. An unknown state is not.
    down = [n for n in trial["watched"] if nodes.get(n, False) is False]
    if trial["state"] == "watching" and down:
        trial.update(state="down", failed=down[0], downAt=now)
    if trial["state"] in ("down", "returning") and any(n != trial["failed"] for n in down):
        trial["multiple"] = True
    if trial["state"] == "down":
        for service, count in ready.items():
            trial["least"][service] = min(count, trial["least"].get(service, count))
        up = {p.name for s in topology.services for p in s.pods if p.ready}
        trial["settled"] = trial["settled"] or not up & set(trial["placed"].get(trial["failed"], ()))
        if trial["failed"] not in down and nodes.get(trial["failed"]) is True:
            trial.update(state="returning", returnedAt=now)
    elif trial["state"] == "returning":
        if trial["failed"] in down:
            trial.update(state="down", returnedAt=None)
        elif all(ready[s] >= n for s, n in trial["baseline"].items()) or now - trial["returnedAt"] > RETURN_SECONDS:
            trial.update(state="recovered", endedAt=now)
    _expire(trial, now)


def _state(before: int, least: int) -> str:
    return "down-before" if not before else "down" if not least else "degraded" if least < before else "available"


def _seconds(trial: dict, service: str) -> float:
    return round(sum(s["to"] - s["from"] for s in _held(trial) if "ready" in s and s["ready"][service] == 0), 1)


def _held(trial: dict) -> list[dict]:
    """Each segment lasts until the next one starts."""
    segments = trial["segments"]
    return [{**s, "to": segments[i + 1]["from"] if i + 1 < len(segments) else s["to"]} for i, s in enumerate(segments)]


def compare(trial: dict) -> dict:
    """Predicted against observed, for the worker that failed (or the chosen one until then)."""
    failed = trial["failed"]
    worker = failed or trial["worker"]
    predicted = trial["predicted"].get(worker)
    if predicted is None:
        return {"verdict": "not-comparable", "reason": "this worker was not assessed at the start", "services": []}
    seen = bool(failed) and trial["settled"] and not trial["multiple"]
    rows = []
    for service, before in trial["baseline"].items():
        observed = _state(before, trial["least"].get(service, before)) if failed and not trial["multiple"] else None
        expected = predicted["services"].get(service)
        rows.append({"service": service, "before": before, "least": trial["least"].get(service) if failed else None,
                     "predicted": expected, "observed": observed, "match": observed == expected if seen else None,
                     "downSeconds": _seconds(trial, service) if failed and before else None})
    counted = [r for r in rows if r["predicted"] != "down-before"]
    out = {"worker": worker, "services": rows, "compared": len(counted), "matched": sum(1 for r in counted if r["match"]),
           "predictedDown": [r["service"] for r in counted if r["predicted"] == "down"],
           "observedDown": [r["service"] for r in counted if r["observed"] == "down"] if seen else None,
           "predictedWorkflows": predicted["failedWorkflows"], "assessedWorkflows": predicted["assessedWorkflows"],
           "derivedWorkflows": _derived(trial, rows) if seen else None, "reason": None}
    if not failed:
        out["verdict"] = "waiting"
    elif trial["multiple"]:
        out.update(verdict="not-comparable", reason="more than one worker went down; the prediction is for one")
    elif not trial["settled"]:
        out["verdict"] = "settling"
        if trial["state"] not in ACTIVE:
            out.update(verdict="not-comparable", reason="the worker came back, or the watch ended, before Kubernetes marked its pods not ready")
    elif trial["state"] in ("watching", "down"):
        out["verdict"] = "provisional"
    else:
        out["verdict"] = "matched" if out["matched"] == out["compared"] else "different"
    return out


def _derived(trial: dict, rows: list[dict]) -> list[str]:
    """Workflows the observed Services would stop, by the Workflow Survival rule. Not a measurement."""
    outcomes = [ServiceOutcome(r["service"], r["observed"], ()) for r in rows]
    baseline = [ServiceOutcome(r["service"], "available" if r["before"] else "down-before", ()) for r in rows]
    bases = [workflow_basis(Workflow.from_dict(w), baseline) for w in trial["workflows"]]
    return [b.workflow.name for b in bases if b.assessed and not calculate_workflow_survival(b, outcomes).survives]


def before_and_after(trials: Sequence[dict]) -> dict | None:
    """The latest comparable trial of each phase, when both failed the same worker."""
    latest: dict[str, tuple[dict, dict]] = {}
    for trial in trials:
        result = compare(trial)
        if trial["state"] not in ACTIVE and result["verdict"] in ("matched", "different"):
            latest[trial["phase"]] = (trial, result)
    if len(latest) < 2:
        return None
    (_, b), (_, a) = latest["before"], latest["after"]
    if b["worker"] != a["worker"]:
        return {"comparable": False, "reason": f"{b['worker']} failed before the change and {a['worker']} after it"}
    return {"comparable": True, "worker": b["worker"],
            "before": {"down": b["observedDown"], "workflows": b["derivedWorkflows"], "matched": b["matched"], "compared": b["compared"]},
            "after": {"down": a["observedDown"], "workflows": a["derivedWorkflows"], "matched": a["matched"], "compared": a["compared"]},
            "assessedWorkflows": a["assessedWorkflows"],
            "outcome": "improved" if len(a["observedDown"]) < len(b["observedDown"]) else
                       "worse" if len(a["observedDown"]) > len(b["observedDown"]) else "same"}

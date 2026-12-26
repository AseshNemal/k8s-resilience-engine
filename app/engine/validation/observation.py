"""Predicted versus Observed: a worker failure compared with the prediction fixed before it.

A trial is one record: the workers that will fail together, the prediction for exactly that set and the ready
replicas per Service at the start, then one sample after another. The states run ``watching`` → ``down`` (a
chosen worker is no longer Ready) → ``returning`` (all are Ready again) → ``recovered`` (every Service has the
replicas it started with).

Service readiness is observed. A workflow has two outcomes besides the prediction: ``derived`` follows from the
observed Services by the Workflow Survival rule, and ``measured`` (``measurement.py``) is what real requests to
the workflow got. A sample that could not be read is unknown, never down.
Kubernetes marks a stopped worker NotReady only after its grace period (about 40 s), and its pods after
that, so a comparison counts only once every pod of every chosen worker was seen not ready (``settled``).
"""

from collections.abc import Sequence
from dataclasses import replace

from app.engine.prediction.node_failure_simulator import simulate_node_failure
from app.engine.prediction.service import workers_of
from app.engine.prediction.service_survival import ServiceOutcome, calculate_service_survival
from app.engine.prediction.workflow_survival import calculate_workflow_survival, workflow_basis
from app.engine.topology.discovery import Topology
from app.engine.validation.measurement import compare_workflows, request_key
from app.engine.workflow_discovery.model import Workflow

ACTIVE = ("watching", "down", "returning")
EXPIRES_SECONDS = 2 * 3600
RETURN_SECONDS = 300
"""How long the Services may take to recover once the workers are back."""
MAX_SEGMENTS = 2000
TAIL_SECONDS = 10.0
"""Every Service must keep its replicas this long to count as recovered."""
USAGE_SECONDS = 3.0
MAX_USAGE = 360


def ready_replicas(topology: Topology) -> dict[str, int]:
    return {s.service: sum(1 for p in s.pods if p.ready) for s in topology.services}


def predict_failure(topology: Topology, workflows: Sequence[Workflow], failed: Sequence[str]) -> dict:
    """Stage 4's prediction for one set of workers failing together, as plain data."""
    baseline = calculate_service_survival(simulate_node_failure(topology, ()))
    services = calculate_service_survival(simulate_node_failure(topology, frozenset(failed)))
    assessed = [b for w in workflows if (b := workflow_basis(w, baseline)).assessed]
    survives = {b.workflow.id: calculate_workflow_survival(b, services).survives for b in assessed}
    return {"services": {o.service: o.state for o in services}, "workflows": survives,
            "failedWorkflows": [b.workflow.name for b in assessed if not survives[b.workflow.id]],
            "assessedWorkflows": len(assessed)}


def predict_each_worker(topology: Topology, workflows: Sequence[Workflow]) -> dict[str, dict]:
    return {w: predict_failure(topology, workflows, (w,)) for w in workers_of(topology)}


def new_trial(trial_id: str, phase: str, workers: Sequence[str], topology: Topology, workflows: Sequence[Workflow], now: float) -> dict:
    """``phase`` is ``before`` or ``after`` the change; ``workers`` fail together."""
    known = workers_of(topology)
    return {
        "id": trial_id, "phase": phase, "state": "watching", "workers": sorted(workers), "startedAt": now, "endedAt": None,
        "predicted": predict_failure(topology, workflows, workers), "baseline": ready_replicas(topology),
        "watched": [n.name for n in topology.nodes if n.name in known and n.ready],
        "placed": sorted({p.name for s in topology.services for p in s.pods if p.node in workers and p.ready}),
        "workflows": [replace(w, evidence=None).to_dict() for w in workflows],
        "failed": [], "unplanned": False, "settledAt": None, "downAt": None, "returnedAt": None, "recoveredAt": None, "least": {},
        "segments": [], "unreadable": None,
        # When the engine stops the workers itself: what it asked Docker to do, and when.
        # ``hold``: seconds they stay stopped, 0 until the effect is recorded, None until the user starts them.
        "stops": False, "hold": 0, "stopAt": None, "startAt": None, "release": False, "workerError": None,
        # CPU (millicores) and memory (MiB) per worker, for the workers Docker can measure.
        "measured": [], "usage": [], "usageEvery": USAGE_SECONDS,
        # The request sent for each workflow, and what came back: [sent, finished, status].
        "requests": [], "answers": {},
    }


def upgrade(trial: dict) -> dict:
    """A record from when a trial had one worker, always stopped by hand, or sent no requests."""
    trial.setdefault("requests", [])
    trial.setdefault("answers", {})
    if "worker" in trial:
        worker, failed = trial.pop("worker"), trial["failed"]
        chosen = failed or worker
        trial.update(workers=[chosen], failed=[failed] if failed else [], unplanned=trial.pop("multiple"),
                     settledAt=trial["downAt"] if trial.pop("settled") else None,
                     predicted=trial["predicted"][chosen], placed=trial["placed"].get(chosen, []),
                     stops=False, hold=0, stopAt=None, startAt=None, release=False, workerError=None, recoveredAt=trial["endedAt"] if trial["state"] == "recovered" else None,
                     measured=[], usage=[], usageEvery=USAGE_SECONDS)
    return trial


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


def add_usage(trial: dict, now: float, cpu: dict[str, int], memory: dict[str, int]) -> None:
    """A worker without a figure is left out, never zero. A long trial keeps every second sample, so its
    record stays small while it covers the whole time."""
    trial["usage"].append({"at": round(now - trial["startedAt"], 1), "cpu": cpu, "memory": memory})
    if len(trial["usage"]) > MAX_USAGE:
        trial["usage"] = trial["usage"][::2]
        trial["usageEvery"] *= 2


def _expire(trial: dict, now: float) -> None:
    held = trial["stopAt"] is not None and trial["startAt"] is None  # ends when they are started again
    if trial["state"] in ACTIVE and not held and now - (trial["startAt"] or trial["startedAt"]) > EXPIRES_SECONDS:
        trial.update(state="expired", endedAt=now)


def advance(trial: dict, topology: Topology, now: float) -> None:
    """Record one sample and move the trial on."""
    trial["unreadable"] = None
    ready = ready_replicas(topology)
    nodes = {n.name: n.ready for n in topology.nodes if n.name in trial["watched"]}
    ready = {s: ready.get(s, 0) for s in trial["baseline"]}
    _extend(trial, now, {"nodes": nodes, "ready": ready})
    # A worker missing from the list was removed from the cluster: down as well. An unknown state is not.
    down = {n for n in trial["watched"] if nodes.get(n, False) is False}
    chosen = set(trial["workers"])
    if trial["state"] == "watching" and down:
        trial.update(state="down", downAt=now)
    if down - chosen:
        trial["unplanned"] = True
    if trial["state"] == "down":
        trial["failed"] = sorted({*trial["failed"], *down & chosen})
        for service, count in ready.items():
            trial["least"][service] = min(count, trial["least"].get(service, count))
        up = {p.name for s in topology.services for p in s.pods if p.ready}
        if trial["settledAt"] is None and set(trial["failed"]) == chosen and not up & set(trial["placed"]):
            trial["settledAt"] = now
        if not down and all(nodes.get(n) is True for n in chosen):
            trial.update(state="returning", returnedAt=now)
    elif trial["state"] == "returning":
        if down & chosen:
            trial.update(state="down", returnedAt=None, recoveredAt=None)
        else:
            whole = all(ready[s] >= n for s, n in trial["baseline"].items())
            trial["recoveredAt"] = (trial["recoveredAt"] or now) if whole else None
            if whole and now - trial["recoveredAt"] >= TAIL_SECONDS or now - trial["returnedAt"] > RETURN_SECONDS:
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
    """Predicted against observed, for the workers that were to fail together."""
    predicted, failed = trial["predicted"], bool(trial["failed"])
    seen = trial["settledAt"] is not None and not trial["unplanned"]
    rows = []
    for service, before in trial["baseline"].items():
        observed = _state(before, trial["least"].get(service, before)) if failed and not trial["unplanned"] else None
        rows.append({"service": service, "before": before, "least": trial["least"].get(service) if failed else None,
                     "predicted": predicted["services"].get(service), "observed": observed,
                     "match": observed == predicted["services"].get(service) if seen else None,
                     "downSeconds": _seconds(trial, service) if failed and before else None})
    counted = [r for r in rows if r["predicted"] != "down-before"]
    out = {"workers": trial["workers"], "services": rows, "compared": len(counted), "matched": sum(1 for r in counted if r["match"]),
           "predictedDown": [r["service"] for r in counted if r["predicted"] == "down"],
           "observedDown": [r["service"] for r in counted if r["observed"] == "down"] if seen else None,
           "predictedWorkflows": predicted["failedWorkflows"], "assessedWorkflows": predicted["assessedWorkflows"],
           "derivedWorkflows": None, "reason": None}
    derived = _derived(trial, rows) if seen else None
    if derived is not None:
        out["derivedWorkflows"] = [w["name"] for w in trial["workflows"] if derived.get(w["id"]) is False]
    out["workflows"] = compare_workflows(trial, predicted.get("workflows", {}), derived)
    measured = [r for r in out["workflows"] if r["match"] is not None]
    out.update(comparedWorkflows=len(measured), matchedWorkflows=sum(1 for r in measured if r["match"]))
    if trial["unplanned"]:
        out.update(verdict="not-comparable", reason="a worker that was not chosen went down as well")
    elif not failed:
        out["verdict"] = "waiting"
    elif trial["settledAt"] is None:
        out["verdict"] = "settling"
        if trial["state"] not in ACTIVE:
            out.update(verdict="not-comparable", reason="the workers came back, or the watch ended, before Kubernetes marked every pod not ready")
    elif trial["state"] in ("watching", "down"):
        out["verdict"] = "provisional"
    else:
        out["verdict"] = "matched" if out["matched"] == out["compared"] else "different"
    return out


def _derived(trial: dict, rows: list[dict]) -> dict[str, bool]:
    """Workflow id → survives, from the observed Services by the Workflow Survival rule. Not a measurement."""
    outcomes = [ServiceOutcome(r["service"], r["observed"], ()) for r in rows]
    baseline = [ServiceOutcome(r["service"], "available" if r["before"] else "down-before", ()) for r in rows]
    bases = [workflow_basis(Workflow.from_dict(w), baseline) for w in trial["workflows"]]
    return {b.workflow.id: calculate_workflow_survival(b, outcomes).survives for b in bases if b.assessed}


def before_and_after(trials: Sequence[dict]) -> dict | None:
    """The latest comparable trial of each phase, when both failed the same workers."""
    latest: dict[str, tuple[dict, dict]] = {}
    for trial in trials:
        result = compare(trial)
        if trial["state"] not in ACTIVE and result["verdict"] in ("matched", "different"):
            latest[trial["phase"]] = (trial, result)
    if len(latest) < 2:
        return None
    (trial_b, b), (trial_a, a) = latest["before"], latest["after"]
    if b["workers"] != a["workers"]:
        return {"comparable": False, "reason": f"{', '.join(b['workers'])} failed before the change and {', '.join(a['workers'])} after it"}
    sent = [{r["workflow"]: request_key(r) for r in trial["requests"]} for trial in (trial_b, trial_a)]
    same = {w for w, key in sent[0].items() if sent[1].get(w) == key}
    outcomes = [{r["id"]: r for r in side["workflows"] if r["measured"] and r["id"] in same} for side in (b, a)]
    both = outcomes[0].keys() & outcomes[1].keys()
    # Only workflows measured both times with the same request: another set would not be the same comparison.
    unanswered = [[r["workflow"] for k, r in side.items() if k in both and r["measured"] != "survives"] for side in outcomes]
    # Worked before the change, and fails after it with every worker up: the change itself broke it.
    broken = [r["workflow"] for r in a["workflows"] if r["id"] in outcomes[0] and r["before"] and r["before"]["failed"]]
    # What users got comes first: more Services up is no help when more workflows fail.
    effect = [(len(lost), len(side["observedDown"])) for lost, side in zip(unanswered, (b, a))]
    return {"comparable": True, "workers": b["workers"],
            "before": {"down": b["observedDown"], "workflows": b["derivedWorkflows"], "measured": unanswered[0], "matched": b["matched"], "compared": b["compared"]},
            "after": {"down": a["observedDown"], "workflows": a["derivedWorkflows"], "measured": unanswered[1], "matched": a["matched"], "compared": a["compared"]},
            "measuredWorkflows": len(both), "assessedWorkflows": a["assessedWorkflows"],
            "broken": broken,
            "outcome": "worse" if broken or effect[1] > effect[0] else "improved" if effect[1] < effect[0] else "same"}

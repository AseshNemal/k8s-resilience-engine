"""Survival at Failure using stage 4 service states on a placement copy."""

from extension_v2.engine.prediction.node_failure_simulator import simulate_node_failure
from extension_v2.engine.prediction.service_survival import calculate_service_survival
from extension_v2.engine.recommendation.model import Model
from extension_v2.engine.topology.discovery import PlacedPod, ServicePlacement, Topology


def at_once(model: Model, pods: list, fail: list[int]) -> dict:
    """Stage 4's rule on the copy: per Service its state, then which workflows fail and what they miss."""
    names = [w.name for w in model.workers]
    topo = Topology(model.app, tuple(ServicePlacement(s.name, tuple(
        PlacedPod(p.name, names[p.w], True, "Running", None) for p in pods if p.svc == si and not p.moved))
        for si, s in enumerate(model.services)), (), ())
    states = [o.state for o in calculate_service_survival(simulate_node_failure(topo, {names[w] for w in fail}))]
    down = [i for i, x in enumerate(states) if x in ("down", "down-before")]
    degraded = [i for i, x in enumerate(states) if x == "degraded"]
    ds = set(down)
    failed = [i for i, w in enumerate(model.workflows) if any(s in ds for s in w.req)]
    missing = {i: [s for s in model.workflows[i].req if s in ds] for i in failed}
    weights = [w.weight for w in model.workflows]
    units = sum(weights) if weights else len(states)
    lost = sum(weights[i] for i in failed) if weights else len(down)
    return {"fail": fail, "down": down, "degraded": degraded, "failed": failed, "missing": missing,
            "lost": sum(p.w in fail and not p.moved for p in pods), "okNow": units - lost, "units": units}

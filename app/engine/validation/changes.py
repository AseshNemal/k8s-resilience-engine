"""Change Targets: the exact fields a recommendation sets on live objects, and what they held before.

Built on the server from the recommendation and the objects as they are now, never from text a page sends.
Only three fields can change: a Deployment's replica count and topology spread, and an autoscaler's
minimum. ``prior`` is stored before anything is written, and Reset writes exactly that back.
"""

import hashlib
import json
from collections.abc import Callable, Sequence

DEPLOYMENT, AUTOSCALER = "Deployment", "HorizontalPodAutoscaler"
API = {DEPLOYMENT: "apps/v1", AUTOSCALER: "autoscaling/v2"}


class ChangeRefused(Exception):
    """The change cannot be made as asked; the message is for the user."""


def read_values(kind: str, obj: dict, keys: Sequence[str]) -> dict:
    spec = obj.get("spec") or {}
    where = {"topologySpreadConstraints": ((spec.get("template") or {}).get("spec") or {})} if kind == DEPLOYMENT else {}
    return {k: where.get(k, spec).get(k) for k in keys}


def to_patch(kind: str, values: dict) -> dict:
    """A JSON merge patch; ``None`` removes the field."""
    spec = {k: v for k, v in values.items() if k != "topologySpreadConstraints"}
    if "topologySpreadConstraints" in values:
        spec["template"] = {"spec": {"topologySpreadConstraints": values["topologySpreadConstraints"]}}
    return {"spec": spec}


def _target(kind: str, name: str, obj: dict, desired: dict, at_least: int | None = None) -> dict:
    return {"kind": kind, "name": name, "desired": desired, "prior": read_values(kind, obj, list(desired)), "atLeast": at_least}


def build_targets(changes: Sequence[dict], services: Sequence[dict], get: Callable[[str, str], dict | None],
                  autoscaler_of: Callable[[str], str | None]) -> list[dict]:
    """``changes`` and ``services`` as the recommendation returned them; ``get(kind, name)`` reads one live
    object and ``autoscaler_of(deployment)`` names the autoscaler that owns its replica count."""
    targets = []
    for change in changes:
        service = services[change["svc"]]
        workload = service["deploys"][0]
        name = workload["name"]
        if workload["kind"] != DEPLOYMENT:
            raise ChangeRefused(f"{service['name']} runs as a {workload['kind']}; only Deployments can be changed from here")
        deployment = get(DEPLOYMENT, name)
        if deployment is None:
            raise ChangeRefused(f"Deployment {name} no longer exists")
        # Spread rules on another key are someone's own and stay.
        rules = change["topologySpreadConstraints"]
        keys = {r["topologyKey"] for r in rules}
        current = read_values(DEPLOYMENT, deployment, ["topologySpreadConstraints"])["topologySpreadConstraints"] or []
        desired = {"topologySpreadConstraints": [r for r in current if r.get("topologyKey") not in keys] + rules}
        at_least = None
        if change["kind"] == "REPLICA_INCREASE":
            desired["replicas"] = max((deployment.get("spec") or {}).get("replicas", 1), 2)
        if change["kind"] == "HPA_MIN_REPLICAS":
            scaler = autoscaler_of(name)
            found = get(AUTOSCALER, scaler) if scaler else None
            if found is None:
                raise ChangeRefused(f"the autoscaler of {name} no longer exists")
            at_least = workload["hpa"]["min"] + 1
            if (found["spec"].get("maxReplicas") or at_least) < at_least:
                raise ChangeRefused(f"autoscaler {scaler} allows at most {found['spec']['maxReplicas']} replica")
            targets.append(_target(AUTOSCALER, scaler, found, {"minReplicas": at_least}))
        targets.append(_target(DEPLOYMENT, name, deployment, desired, at_least))
    return targets


def digest(cluster_uid: str, namespace: str, targets: Sequence[dict]) -> str:
    """What the user reviewed: anything different at apply time is refused."""
    text = json.dumps([cluster_uid, namespace, list(targets)], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def change_id(changes: Sequence[dict], services: Sequence[dict]) -> str:
    """The same for the same change across scans; candidate numbers are not."""
    return "+".join(sorted(f"{c['kind']}:{services[c['svc']]['name']}" for c in changes))

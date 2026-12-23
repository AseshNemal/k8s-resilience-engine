"""Validation API: predicted versus observed, and applying or resetting one recommendation.

Every answer is HTTP 200 with ``ok`` (the Docker Desktop SDK drops other bodies). Apply, Reset and stopping or
starting workers change the cluster, so they answer only inside Docker Desktop (``allow_settings_writes``). Apply takes the id of a
recommendation and the digest of the writes the user reviewed; the server works both out again and refuses
anything that no longer matches. The page never sends a patch.
"""

from fastapi import APIRouter, FastAPI, Query, Request
from pydantic import BaseModel, Field

from extension_v2.engine.validation.changes import ChangeRefused, change_id
from extension_v2.engine.validation.observation import predict_each_worker, predict_failure, ready_replicas
from extension_v2.engine.workflow_discovery.compose import for_application
from extension_v2.engine.workflow_discovery.store import StoreError
from extension_v2.integrations.kubernetes.client import KubernetesClient, open_client
from extension_v2.integrations.status import IntegrationError
from extension_v2.recommendation.routes import run as recommend
from extension_v2.scans import Progress
from extension_v2.validation.experiments import Refused, live_view, read_topology
from extension_v2.validation.store import ExperimentStoreError

router = APIRouter(prefix="/api/validation")
MAX_OPTIONS = 5
FAILURES = (IntegrationError, StoreError, ExperimentStoreError, Refused, ChangeRefused)


class Scope(BaseModel):
    namespace: str


class Trial(Scope):
    workers: list[str]
    stop: bool
    """The engine stops and starts them; otherwise the user does, and it only watches."""
    hold: int | None = Field(default=0, ge=0, le=24 * 3600)
    """Seconds they stay stopped; 0: until the effect is recorded; null: until the user starts them."""


class Apply(Scope):
    change: str
    digest: str


def opener(app: FastAPI) -> KubernetesClient:
    return (getattr(app.state, "open_cluster", None) or (lambda: open_client(app.state.settings)))()


def _fail(error: Exception) -> dict:
    code = getattr(error, "code", None) or {StoreError: "WORKFLOWS_UNREADABLE", ExperimentStoreError: "EXPERIMENTS_UNREADABLE"}.get(
        type(error), "CHANGE_REFUSED")
    return {"ok": False, "error": {"code": getattr(code, "value", code), "message": getattr(error, "message", None) or str(error)}}


def _uid(app: FastAPI) -> str:
    with opener(app) as kube:
        return kube.cluster_uid()


@router.get("")
def status(request: Request, namespace: str) -> dict:
    app = request.app
    try:
        uid = _uid(app)
        experiments = app.state.experiments
        return {"ok": True, "experiment": experiments.current(uid, namespace), "history": experiments.history(uid, namespace),
                "canChange": app.state.settings.allow_settings_writes}
    except FAILURES as error:
        return _fail(error)


def _options(app: FastAPI, namespace: str, only: str | None = None) -> list[dict]:
    """The leading Deployment changes of stage 5, each with its exact writes. ``only`` keeps one."""
    answer = recommend(app, namespace, "", Progress())
    if not answer["ok"]:
        raise Refused(answer["error"]["code"], answer["error"]["message"])
    run, model = answer["run"], answer["model"]
    workers = [w["name"] for w in model["workers"]]
    names = [s["name"] for s in model["services"]]
    singles = [k for k, failed in enumerate(run["sets"]) if len(failed) == 1]

    def outcome(candidate: dict) -> dict:
        return {workers[run["sets"][k][0]]: {"down": [names[i] for i in candidate["res"][k]["down"]],
                                             "workflows": [model["workflows"][i]["name"] for i in candidate["res"][k]["failed"]]}
                for k in singles}

    options = []
    with opener(app) as kube:
        for index in run["ranked"]:
            candidate = run["cands"][index]
            option = {"id": change_id(candidate["changes"], model["services"]), "label": candidate["label"],
                      "notRead": candidate["unknown"], "addedPods": candidate["pods"], "score": candidate["score"],
                      "baseScore": run["cands"][0]["score"], "predicted": outcome(candidate),
                      "placement": [{"service": names[p["svc"]], "worker": workers[p["w"]], "added": p["sim"]}
                                    for p in candidate["r"]["pods"] if not p["moved"]]}
            if only is not None and option["id"] != only:
                continue
            try:
                option |= app.state.experiments.prepare(kube, answer["clusterUid"], namespace, candidate["changes"], model["services"])
            except ChangeRefused as refused:
                if only is not None:
                    raise
                option["refused"] = str(refused)
            options.append(option)
            if len(options) == MAX_OPTIONS:
                break
    return options


@router.get("/plan")
def plan(request: Request, namespace: str, workers: list[str] = Query(default=[])) -> dict:
    """The application as it stands: what each worker's failure is predicted to take down, and what
    ``workers`` failing together would."""
    app = request.app
    try:
        with opener(app) as kube:
            uid = kube.cluster_uid()
            topology = read_topology(kube, namespace)
            containers = app.state.experiments.containers(kube) if app.state.settings.allow_settings_writes else {}
        workflows = for_application(app.state.workflows.all(), uid, namespace)
        return {"ok": True, "live": live_view(topology), "ready": ready_replicas(topology),
                "predicted": predict_each_worker(topology, workflows), "containers": containers,
                "together": predict_failure(topology, workflows, workers) if workers else None, "workflows": len(workflows)}
    except FAILURES as error:
        return _fail(error)


@router.get("/changes")
def changes(request: Request, namespace: str) -> dict:
    try:
        return {"ok": True, "options": _options(request.app, namespace)}
    except FAILURES as error:
        return _fail(error)


@router.get("/evidence")
def evidence(request: Request, namespace: str) -> dict:
    try:
        return {"ok": True, "evidence": request.app.state.experiments.evidence(_uid(request.app), namespace)}
    except FAILURES as error:
        return _fail(error)


def _do(request: Request, namespace: str, action, *, writes: bool = False) -> dict:
    if writes and not request.app.state.settings.allow_settings_writes:
        return {"ok": False, "error": {"code": "WRITES_DISABLED", "message": "the cluster can be changed only inside Docker Desktop"}}
    try:
        action(_uid(request.app))
    except FAILURES as error:
        return _fail(error)
    return status(request, namespace)


@router.post("/trial/start")
def start_trial(body: Trial, request: Request) -> dict:
    return _do(request, body.namespace, lambda uid: request.app.state.experiments.start_trial(uid, body.namespace, body.workers, body.stop, body.hold),
               writes=body.stop)


@router.post("/workers/start")
def start_workers(body: Scope, request: Request) -> dict:
    return _do(request, body.namespace, lambda uid: request.app.state.experiments.start_workers(uid), writes=True)


@router.post("/trial/stop")
def stop_trial(body: Scope, request: Request) -> dict:
    return _do(request, body.namespace, lambda uid: request.app.state.experiments.stop_trial(uid, body.namespace))


@router.post("/apply")
def apply(body: Apply, request: Request) -> dict:
    app = request.app

    def action(uid: str) -> None:
        found = _options(app, body.namespace, body.change)
        if not found:
            raise Refused("CHANGE_OUTDATED", "this is no longer a recommended change; review the changes again")
        app.state.experiments.apply(uid, body.namespace, found[0], found[0], body.digest)

    return _do(request, body.namespace, action, writes=True)


@router.post("/reset")
def reset(body: Scope, request: Request) -> dict:
    return _do(request, body.namespace, lambda uid: request.app.state.experiments.reset(uid, body.namespace), writes=True)


@router.post("/keep")
def keep(body: Scope, request: Request) -> dict:
    return _do(request, body.namespace, lambda uid: request.app.state.experiments.keep(uid, body.namespace))


@router.post("/close")
def close(body: Scope, request: Request) -> dict:
    return _do(request, body.namespace, lambda uid: request.app.state.experiments.close(uid, body.namespace))

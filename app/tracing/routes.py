"""Tracing API: the trace switch's state, and On, Off and Remove.

Every answer is HTTP 200 with ``ok`` (the Docker Desktop SDK drops other bodies). On, Off and Remove change
the cluster, so they answer only inside Docker Desktop (``allow_settings_writes``), and On needs the user's
consent once per cluster: the first call without it answers ``CONSENT_NEEDED`` with what On will do.
"""

from fastapi import APIRouter, Request
from pydantic import BaseModel

from extension_v2.integrations.status import IntegrationError
from extension_v2.workflows import routes as workflow_routes

router = APIRouter(prefix="/api/tracing")
EXPERIMENT_BUSY = "an experiment on the Validate page is running; switching tracing would restart the application"

WHAT_ON_DOES = [
    "Adds Linkerd (a small service mesh) and a trace collector to your cluster, about 200 MB in total.",
    "Restarts the application's Deployments once, so each pod gets a proxy that reports its requests.",
    "Turns itself off when you stop watching, or after a quiet period: the Deployments restart again without the proxy and the tracing parts stop.",
    "Never changes your application's code, images or settings.",
]


class TurnOn(BaseModel):
    namespace: str
    consent: bool = False


def _uid(request: Request) -> str:
    return workflow_routes._read_applications(request)[0]


@router.get("")
def status(request: Request) -> dict:
    try:
        uid, applications = workflow_routes._read_applications(request)
    except IntegrationError as error:
        return workflow_routes._failure(error.code.value, error.message)
    return {"ok": True, "tracing": request.app.state.tracing.status(uid), "whatOnDoes": WHAT_ON_DOES,
            "applications": sorted(applications),
            "canChange": request.app.state.settings.allow_settings_writes}


@router.post("/on")
def turn_on(body: TurnOn, request: Request) -> dict:
    if not request.app.state.settings.allow_settings_writes:
        return workflow_routes._failure("WRITES_DISABLED", "tracing can be turned on only inside Docker Desktop")
    switch = request.app.state.tracing
    if request.app.state.experiments.busy():
        return workflow_routes._failure("TRACING_BUSY", EXPERIMENT_BUSY)
    try:
        uid, applications = workflow_routes._read_applications(request)
    except IntegrationError as error:
        return workflow_routes._failure(error.code.value, error.message)
    if body.namespace not in applications:
        return workflow_routes._failure("TRACING_INVALID", f"{body.namespace!r} is not an application of this cluster")
    if not switch.status(uid)["consented"]:
        if not body.consent:
            return {"ok": False, "error": {"code": "CONSENT_NEEDED", "message": "tracing changes your cluster"},
                    "whatOnDoes": WHAT_ON_DOES}
        switch.consent(uid)
    current = switch.status(uid)
    if current["state"] == "on" and current["namespace"] == body.namespace:
        switch.touch()
        return {"ok": True, "tracing": current}
    if current["state"] == "on":
        return workflow_routes._failure("TRACING_BUSY", f"tracing is on for {current['namespace']}; turn it off first")
    if switch.begin("on", uid, body.namespace) is None:
        return workflow_routes._failure("TRACING_BUSY", "tracing is changing; wait for it to finish")
    return {"ok": True, "tracing": switch.status(uid)}


def _stop(request: Request, kind: str) -> dict:
    if not request.app.state.settings.allow_settings_writes:
        return workflow_routes._failure("WRITES_DISABLED", "tracing can be changed only inside Docker Desktop")
    try:
        uid = _uid(request)
    except IntegrationError as error:
        return workflow_routes._failure(error.code.value, error.message)
    switch = request.app.state.tracing
    if request.app.state.experiments.busy():
        return workflow_routes._failure("TRACING_BUSY", EXPERIMENT_BUSY)
    if switch.begin(kind, uid) is None:
        return workflow_routes._failure("TRACING_BUSY", "tracing is changing; wait for it to finish")
    return {"ok": True, "tracing": switch.status(uid)}


@router.post("/off")
def turn_off(request: Request) -> dict:
    return _stop(request, "off")


@router.post("/remove")
def remove(request: Request) -> dict:
    return _stop(request, "remove")

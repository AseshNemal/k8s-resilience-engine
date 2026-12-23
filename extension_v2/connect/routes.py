"""Connection run API.

Every answer is HTTP 200 except an unknown run ID: the Docker Desktop SDK drops the body of any other
status, and a missing run is the only case the page cannot handle from the body.
"""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from extension_v2.connect import credential
from extension_v2.integrations.status import IntegrationError

router = APIRouter(prefix="/api/connect")


class Credential(BaseModel):
    kubeconfig: str


@router.post("")
def start(request: Request) -> dict:
    """Start a connection run, or return the one in progress."""
    return request.app.state.runner.start()


@router.post("/credential")
def save_credential(body: Credential, request: Request) -> dict:
    """Save the kubeconfig the host helper made for the backend's account, then check the connection again."""
    if not request.app.state.settings.allow_settings_writes:
        return {"ok": False, "error": {"code": "WRITES_DISABLED", "message": "a cluster can be connected only inside Docker Desktop"}}
    try:
        credential.save(body.kubeconfig, request.app.state.settings.kubeconfig)
    except IntegrationError as error:
        return {"ok": False, "error": {"code": error.code.value, "message": error.message}}
    except OSError:
        return {"ok": False, "error": {"code": "CREDENTIAL_NOT_SAVED", "message": "the backend could not save the kubeconfig"}}
    return {"ok": True, "run": request.app.state.runner.start()}


@router.get("/latest")
def latest(request: Request) -> dict:
    """The most recent run, or ``{"run": null}`` before the first one."""
    return {"run": request.app.state.runner.latest()}


@router.get("/{run_id}")
def get(run_id: str, request: Request) -> dict:
    run = request.app.state.runner.get(run_id)
    if run is None:
        raise HTTPException(404, "unknown connection run")
    return run

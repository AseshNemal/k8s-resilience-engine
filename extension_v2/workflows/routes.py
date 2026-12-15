"""Workflow API: the workflows of the connected cluster, and declaring or removing one.

Every answer is HTTP 200 with ``ok``, because the Docker Desktop SDK drops the body of other statuses.
Declaring and removing answer only when ``allow_settings_writes`` is set (inside the extension). Each
request reads the cluster again, so the services offered and checked are the ones that exist now.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Request
from pydantic import BaseModel

from extension_v2.connect.checks import find_applications
from extension_v2.engine.workflow_discovery.store import StoreError
from extension_v2.engine.workflow_discovery.validate import WorkflowRefused, declare
from extension_v2.integrations.kubernetes.client import open_client
from extension_v2.integrations.status import IntegrationError

router = APIRouter(prefix="/api/workflows")
WRITES_DISABLED = {"ok": False, "error": {"code": "WRITES_DISABLED",
                                          "message": "workflows can be changed only inside Docker Desktop"}}


class DeclaredService(BaseModel):
    service: str
    role: str


class Declaration(BaseModel):
    name: str
    namespace: str
    services: list[DeclaredService]


def _failure(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


def _read_cluster(request: Request) -> tuple[str, dict[str, list[str]]]:
    """The cluster's UID and its applications as namespace → Service names."""
    settings = request.app.state.settings
    opener = getattr(request.app.state, "open_cluster", None) or (lambda: open_client(settings))
    with opener() as kube:
        uid = kube.cluster_uid()
        applications = find_applications(kube.list_services(), kube.list_deployments(), settings.system_namespaces)
    return uid, {namespace: sorted(s.name for s in services) for namespace, services in applications.items()}


@router.get("")
def list_workflows(request: Request) -> dict:
    """The connected cluster's workflows. A service that has since gone from the cluster is named in ``missing``."""
    try:
        uid, applications = _read_cluster(request)
        workflows = request.app.state.workflows.all()
    except IntegrationError as error:
        return _failure(error.code.value, error.message)
    except StoreError as error:
        return _failure("WORKFLOWS_UNREADABLE", str(error))
    here = []
    for workflow in workflows:
        if workflow.cluster_uid != uid:
            continue
        present = set(applications.get(workflow.namespace, []))
        here.append({**workflow.to_dict(), "missing": [s.service for s in workflow.services if s.service not in present]})
    return {
        "ok": True,
        "clusterUid": uid,
        "writesAllowed": request.app.state.settings.allow_settings_writes,
        "applications": [{"namespace": n, "services": s} for n, s in applications.items()],
        "workflows": here,
        "otherClusters": len(workflows) - len(here),
    }


@router.post("")
def declare_workflow(body: Declaration, request: Request) -> dict:
    if not request.app.state.settings.allow_settings_writes:
        return WRITES_DISABLED
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        uid, applications = _read_cluster(request)
        workflow = request.app.state.workflows.add(lambda existing: declare(
            body.name, body.namespace, [(s.service, s.role) for s in body.services],
            applications=applications, existing=existing, cluster_uid=uid, now=now,
        ))
    except IntegrationError as error:
        return _failure(error.code.value, error.message)
    except WorkflowRefused as error:
        return _failure(error.code, error.message)
    except (StoreError, OSError):
        return _failure("WORKFLOWS_NOT_SAVED", "the backend could not save the workflow")
    return {"ok": True, "workflow": {**workflow.to_dict(), "missing": []}}


@router.post("/{workflow_id}/delete")
def delete_workflow(workflow_id: str, request: Request) -> dict:
    if not request.app.state.settings.allow_settings_writes:
        return WRITES_DISABLED
    try:
        removed = request.app.state.workflows.remove(workflow_id)
    except (StoreError, OSError):
        return _failure("WORKFLOWS_NOT_SAVED", "the backend could not change the saved workflows")
    return {"ok": True} if removed else _failure("WORKFLOW_NOT_FOUND", "that workflow no longer exists")

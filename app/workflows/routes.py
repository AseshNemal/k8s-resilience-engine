"""Workflow API: the workflows of the connected cluster, the workflows observed in traces, and saving,
revising or removing one. A declared workflow may contain other workflows (sub-workflows).

Every answer is HTTP 200 with ``ok``, because the Docker Desktop SDK drops the body of other statuses.
Saving and removing answer only when ``allow_settings_writes`` is set (inside the extension). Each request
reads the cluster (and traces) again, so what is offered and checked is what exists now.
"""

from dataclasses import replace
from datetime import datetime, timezone

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.connect.checks import find_applications
from app.engine.workflow_discovery.compose import CompositionError, expand, used_by
from app.engine.workflow_discovery.model import Entry
from app.engine.workflow_discovery.service import Discovery, ObservedWorkflow, discover_workflows
from app.engine.workflow_discovery.store import StoreError
from app.engine.workflow_discovery.validate import WorkflowRefused, adopt, declare
from app.integrations.kubernetes.client import open_client
from app.integrations.kubernetes.models import Service
from app.integrations.status import IntegrationError
from app.integrations.traces.attribution import open_attributing
from app.integrations.traces.jaeger import JaegerTraceSource
from app.integrations.traces.models import TraceBatch

router = APIRouter(prefix="/api/workflows")
WRITES_DISABLED = {"ok": False, "error": {"code": "WRITES_DISABLED",
                                          "message": "workflows can be changed only inside Docker Desktop"}}


class DeclaredService(BaseModel):
    service: str
    role: str


class DeclaredPart(BaseModel):
    workflow: str
    role: str


class DeclaredEntry(BaseModel):
    service: str
    port: int
    path: str
    first: list[str] = []


class Declaration(BaseModel):
    name: str
    namespace: str
    services: list[DeclaredService] = []
    parts: list[DeclaredPart] = []
    entry: DeclaredEntry | None = None
    partOnly: bool = False


MAX_PATH = 300
MAX_FIRST = 5
"""Paths requested before the entry."""


def check_path(path: str) -> str | None:
    """Why a path is refused, or ``None``. Only an absolute path on the Service, never another address."""
    if not path.startswith("/") or path.startswith("//") or len(path) > MAX_PATH:
        return f"the path must start with / and be at most {MAX_PATH} characters"
    if any(c in path for c in "\\#\r\n\t ") or ".." in path.split("?")[0].split("/"):
        return "the path may not contain spaces, backslashes, # or .. segments"
    return None


class ObservedKey(BaseModel):
    namespace: str
    entryService: str
    operation: str


class ObservedChoice(ObservedKey):
    name: str | None = None
    """Given by the person reviewing it; else the operation."""
    roles: dict[str, str] | None = None
    """Service → role, for the services whose role the person changed."""
    session: str | None = None
    """A live session: the workflow is rebuilt from that session's traces instead of the recent window."""


def _failure(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


def _read_applications(request: Request) -> tuple[str, dict[str, list[Service]]]:
    """The cluster's UID and its applications as namespace → Services."""
    settings = request.app.state.settings
    opener = getattr(request.app.state, "open_cluster", None) or (lambda: open_client(settings))
    with opener() as kube:
        uid = kube.cluster_uid()
        return uid, find_applications(kube.list_services(), kube.list_deployments(), settings.system_namespaces)


def trace_opener(request: Request):
    """Jaeger, with mesh proxy spans attributed to their Services (``integrations.traces.attribution``)."""
    s = request.app.state
    index = getattr(s, "pod_index", None)
    if getattr(s, "open_traces", None):
        return s.open_traces
    if index is not None:
        return lambda: open_attributing(s.settings, index)
    return lambda: JaegerTraceSource(s.settings.jaeger_url, s.settings.request_timeout)


def excluded_ids(state) -> set[str]:
    """Trace IDs discovery leaves out: Explore's probes and crawls (``workflows.explore``), including those
    of a run still going. They find pages; they are not journeys."""
    runs = getattr(state, "explore", None)
    if runs is None:
        return set()
    current = runs.current.probe_ids if runs.current else set()
    return runs.probe_ids | current


def saved_keys(workflows, uid: str) -> set[tuple[str, str, str]]:
    return {(w.namespace, w.evidence["entryService"], w.evidence["operation"])
            for w in workflows if w.cluster_uid == uid and w.source == "observed" and w.evidence}


def observed_to_dict(w: ObservedWorkflow, saved: set, rejected: set) -> dict:
    return {
        "key": "/".join(w.key), "namespace": w.namespace, "entryService": w.entry_service, "operation": w.operation,
        "requests": w.requests, "enough": w.enough, "saved": w.key in saved, "rejected": w.key in rejected,
        "services": [{"service": o.service, "role": o.evidence.role, "requests": o.evidence.requests,
                      "share": o.evidence.share, "errors": o.evidence.errors, "failedWith": o.evidence.failed_with}
                     for o in w.services],
        "calls": [{"caller": c, "callee": e, "requests": n} for c, e, n in w.calls],
        "unlinked": list(w.unlinked),
    }


def _discover(request: Request) -> tuple[str, TraceBatch, Discovery]:
    s = request.app.state.settings
    uid, applications = _read_applications(request)
    opener = trace_opener(request)
    with opener() as source:
        batch = source.read_traces(s.trace_lookback_seconds, s.trace_max_services, s.trace_per_service)
    probes = excluded_ids(request.app.state)
    traces = [t for t in batch.traces if t.trace_id not in probes]
    return uid, batch, discover_workflows(traces, applications,
                                   required_share=s.workflow_required_share, min_requests=s.workflow_min_requests)


def _described(workflow, workflows, present: set[str]) -> dict:
    """A workflow as the page shows it: its parts by name, who contains it, and every service it needs."""
    by_id = {w.id: w for w in workflows if w.cluster_uid == workflow.cluster_uid and w.namespace == workflow.namespace}
    try:
        expanded = [{"service": e.service, "role": e.role, "via": list(e.via)} for e in expand(workflow, by_id)]
        problem = None
    except CompositionError as error:
        expanded, problem = [], error.message
    parents = used_by(workflow.id, by_id.values())
    return {
        **workflow.to_dict(),
        "partNames": {p.workflow_id: by_id[p.workflow_id].name for p in workflow.parts if p.workflow_id in by_id},
        "usedBy": [{"id": w.id, "name": w.name} for w in parents],
        "expanded": expanded,
        "problem": problem,
        "counted": not workflow.part_only,
        "missing": sorted({e["service"] for e in expanded if e["service"] not in present}),
    }


@router.get("")
def list_workflows(request: Request) -> dict:
    """The connected cluster's workflows. A service that has since gone from the cluster is named in ``missing``."""
    try:
        uid, applications = _read_applications(request)
        workflows = request.app.state.workflows.all()
    except IntegrationError as error:
        return _failure(error.code.value, error.message)
    except StoreError as error:
        return _failure("WORKFLOWS_UNREADABLE", str(error))
    here = [w for w in workflows if w.cluster_uid == uid]
    return {
        "ok": True,
        "clusterUid": uid,
        "writesAllowed": request.app.state.settings.allow_settings_writes,
        "applications": [{"namespace": n, "services": sorted(x.name for x in s),
                          "ports": {x.name: list(x.ports) for x in s}} for n, s in applications.items()],
        "workflows": [_described(w, here, {x.name for x in applications.get(w.namespace, [])}) for w in here],
        "otherClusters": len(workflows) - len(here),
    }


def _entry(e: DeclaredEntry | None, namespace: str, applications) -> Entry | None:
    if e is None:
        return None
    service = next((s for s in applications.get(namespace, []) if s.name == e.service), None)
    if service is None:
        raise WorkflowRefused("WORKFLOW_UNKNOWN_SERVICE", f"{namespace} has no service named {e.service}")
    if e.port not in service.ports:
        raise WorkflowRefused("WORKFLOW_INVALID", f"{e.service} does not declare TCP port {e.port}")
    if len(e.first) > MAX_FIRST:
        raise WorkflowRefused("WORKFLOW_INVALID", f"at most {MAX_FIRST} paths can come before the last one")
    for path in (*e.first, e.path):
        refused = check_path(path)
        if refused:
            raise WorkflowRefused("WORKFLOW_INVALID", refused)
    return Entry(e.service, e.port, e.path, tuple(e.first))


def _save_declaration(body: Declaration, request: Request, workflow_id: str | None) -> dict:
    if not request.app.state.settings.allow_settings_writes:
        return WRITES_DISABLED
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        uid, found = _read_applications(request)
        names = {n: sorted(s.name for s in v) for n, v in found.items()}
        entry = _entry(body.entry, body.namespace, found)
        make = lambda existing: declare(
            body.name, body.namespace, [(s.service, s.role) for s in body.services],
            applications=names, existing=existing, cluster_uid=uid, now=now,
            parts=[(p.workflow, p.role) for p in body.parts], entry=entry, workflow_id=workflow_id,
            part_only=body.partOnly,
        )
        store = request.app.state.workflows
        workflow = store.replace(workflow_id, make) if workflow_id else store.add(make)
        here = [w for w in store.all() if w.cluster_uid == uid]
    except IntegrationError as error:
        return _failure(error.code.value, error.message)
    except WorkflowRefused as error:
        return _failure(error.code, error.message)
    except (StoreError, OSError):
        return _failure("WORKFLOWS_NOT_SAVED", "the backend could not save the workflow")
    return {"ok": True, "workflow": _described(workflow, here, set(names.get(workflow.namespace, [])))}


@router.post("")
def declare_workflow(body: Declaration, request: Request) -> dict:
    return _save_declaration(body, request, None)


@router.post("/{workflow_id}/update")
def revise_workflow(workflow_id: str, body: Declaration, request: Request) -> dict:
    """Revise a declared workflow; the workflows that contain it see the change."""
    return _save_declaration(body, request, workflow_id)


@router.post("/{workflow_id}/entry")
def set_entry(workflow_id: str, body: DeclaredEntry, request: Request) -> dict:
    """The request that stands for a workflow, declared or observed. Its services and roles do not change."""
    if not request.app.state.settings.allow_settings_writes:
        return WRITES_DISABLED
    try:
        uid, found = _read_applications(request)

        def make(existing):
            workflow = next((w for w in existing if w.id == workflow_id and w.cluster_uid == uid), None)
            if workflow is None:
                raise WorkflowRefused("WORKFLOW_NOT_FOUND", "that workflow no longer exists")
            return replace(workflow, entry=_entry(body, workflow.namespace, found))

        workflow = request.app.state.workflows.replace(workflow_id, make)
    except IntegrationError as error:
        return _failure(error.code.value, error.message)
    except WorkflowRefused as error:
        return _failure(error.code, error.message)
    except (StoreError, OSError):
        return _failure("WORKFLOWS_NOT_SAVED", "the backend could not save the workflow")
    return {"ok": True, "entry": workflow.to_dict()["entry"]}


@router.post("/{workflow_id}/delete")
def delete_workflow(workflow_id: str, request: Request) -> dict:
    """A workflow that another one contains is not removed: remove it from those first."""
    if not request.app.state.settings.allow_settings_writes:
        return WRITES_DISABLED

    def guard(existing) -> None:
        parents = used_by(workflow_id, existing)
        if parents:
            names = ", ".join(repr(w.name) for w in parents)
            raise WorkflowRefused("WORKFLOW_IN_USE", f"{names} contain{'s' if len(parents) == 1 else ''} this workflow; remove it there first")

    try:
        removed = request.app.state.workflows.remove(workflow_id, guard)
    except WorkflowRefused as error:
        return _failure(error.code, error.message)
    except (StoreError, OSError):
        return _failure("WORKFLOWS_NOT_SAVED", "the backend could not change the saved workflows")
    return {"ok": True} if removed else _failure("WORKFLOW_NOT_FOUND", "that workflow no longer exists")


@router.get("/observed")
def observed_workflows(request: Request) -> dict:
    """Workflows found in the recent traces, with each service's candidate role and the counts behind it."""
    s = request.app.state.settings
    try:
        uid, batch, discovery = _discover(request)
        saved = saved_keys(request.app.state.workflows.all(), uid)
        rejected = request.app.state.workflows.rejected(uid)
    except IntegrationError as error:
        return _failure(error.code.value, error.message)
    except StoreError as error:
        return _failure("WORKFLOWS_UNREADABLE", str(error))
    return {
        "ok": True,
        "lookbackMinutes": s.trace_lookback_seconds // 60,
        "traces": len(batch.traces),
        "skippedServices": list(batch.skipped_services),
        "minRequests": s.workflow_min_requests,
        "requiredShare": s.workflow_required_share,
        "workflows": [observed_to_dict(w, saved, rejected) for w in discovery.workflows],
        "unlinked": [{"traceService": u.trace_service, "operation": u.operation, "requests": u.requests,
                      "namespaces": list(u.namespaces)} for u in discovery.unlinked],
    }


@router.post("/observed")
def save_observed_workflow(body: ObservedChoice, request: Request) -> dict:
    """Save one observed workflow, found again in the traces now: the client names it, the server builds it."""
    s = request.app.state.settings
    if not s.allow_settings_writes:
        return WRITES_DISABLED
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        if body.session:
            session = request.app.state.live.get(body.session)
            if session is None:
                return _failure("LIVE_SESSION_UNKNOWN", "this live session is no longer kept; start again")
            uid, applications = _read_applications(request)
            if uid != session.cluster_uid:
                return _failure("CLUSTER_CHANGED", "the live session was started on another cluster")
            with session.lock:
                moment = datetime.now(timezone.utc).timestamp()
                traces = session.settled(moment)
            lookback = int(moment - session.started)
            discovery = discover_workflows(traces, applications, required_share=s.workflow_required_share,
                                           min_requests=s.workflow_min_requests)
        else:
            uid, _, discovery = _discover(request)
            lookback = s.trace_lookback_seconds
        key = (body.namespace, body.entryService, body.operation)
        observed = next((w for w in discovery.workflows if w.key == key), None)
        if observed is None:
            return _failure("WORKFLOW_NOT_OBSERVED", "that workflow is no longer in the recent traces")
        workflow = request.app.state.workflows.add(lambda existing: adopt(
            observed, existing=existing, cluster_uid=uid, now=now,
            lookback_seconds=lookback, required_share=s.workflow_required_share,
            name=body.name, roles=body.roles,
        ))
    except IntegrationError as error:
        return _failure(error.code.value, error.message)
    except WorkflowRefused as error:
        return _failure(error.code, error.message)
    except (StoreError, OSError):
        return _failure("WORKFLOWS_NOT_SAVED", "the backend could not save the workflow")
    return {"ok": True, "workflow": {**workflow.to_dict(), "missing": []}}


def _set_rejected(body: ObservedKey, request: Request, rejected: bool) -> dict:
    if not request.app.state.settings.allow_settings_writes:
        return WRITES_DISABLED
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        uid, _ = _read_applications(request)
        request.app.state.workflows.set_rejected(uid, (body.namespace, body.entryService, body.operation), rejected, now)
    except IntegrationError as error:
        return _failure(error.code.value, error.message)
    except (StoreError, OSError):
        return _failure("WORKFLOWS_NOT_SAVED", "the backend could not record the decision")
    return {"ok": True}


@router.post("/observed/reject")
def reject_observed_workflow(body: ObservedKey, request: Request) -> dict:
    """Hide a suggestion on this cluster: found again in later traces, it stays rejected until restored."""
    return _set_rejected(body, request, True)


@router.post("/observed/restore")
def restore_observed_workflow(body: ObservedKey, request: Request) -> dict:
    return _set_rejected(body, request, False)

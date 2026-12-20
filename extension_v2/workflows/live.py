"""Live discovery: watch requests arrive in the traces and see Root-Span Grouping, Frequency Classification
and Call-Graph Extraction sort them into workflows while they come in.

"Start" opens a session; it makes no application send traces, it only reads what Jaeger has. Nothing runs
in the background: each poll from the page reads the traces that arrived since the last poll (with an
overlap, because spans of one trace arrive at different times), adds them to the session and runs the
algorithms again over every request the session has seen. Jaeger cannot push, so polling is the only way.

A trace is shown only once it has settled (its first span started at least ``SETTLE_SECONDS`` ago), so a
request is not drawn with half its services and then redrawn. Sessions live in memory only and keep at most
``MAX_TRACES`` traces; past that the session stops taking more and says so.
"""

import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timezone

from fastapi import APIRouter, Request

from extension_v2.engine.workflow_discovery.service import discover_workflows
from extension_v2.engine.workflow_discovery.store import StoreError
from extension_v2.integrations.status import IntegrationError
from extension_v2.integrations.traces.models import Trace
from extension_v2.workflows import routes as workflow_routes

SETTLE_SECONDS = 8
"""Mesh proxies export spans in batches, so a trace can look finished before its callers' spans arrive;
at 4 s a downstream call was briefly shown as a request of its own on real Bookinfo with Linkerd."""
OVERLAP_SECONDS = 30
MAX_TRACES = 5000
MAX_EVENTS = 200
"""New requests sent in one poll; older ones of a burst are counted but not drawn one by one."""
APPLICATIONS_TTL = 30
"""The cluster's Services are read again after this many seconds, not on every poll."""
KEEP_SESSIONS = 4

router = APIRouter(prefix="/api/workflows/live")


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds")


def _start_us(trace: Trace) -> int | None:
    starts = [s.start_us for s in trace.spans if s.start_us is not None]
    return min(starts) if starts else None


class LiveSession:
    def __init__(self, cluster_uid: str, now: float, namespace: str = "") -> None:
        self.id = uuid.uuid4().hex
        self.cluster_uid = cluster_uid
        self.namespace = namespace
        self.started = now
        self.last_read: float | None = None
        self.running = True
        self.full = False
        self.polls = 0
        self._traces: dict[str, Trace] = {}
        self._shown: set[str] = set()
        self._applications: tuple[float, dict] | None = None
        self.lock = threading.Lock()

    def window_seconds(self, now: float) -> int:
        """How far back the next read reaches: since the last read plus the overlap, never before the start."""
        since = self.started if self.last_read is None else max(self.started, self.last_read - OVERLAP_SECONDS)
        return max(1, int(now - since) + 1)

    def absorb(self, traces: tuple[Trace, ...], now: float) -> None:
        """Add new traces; a trace read again with more spans (late arrivals) replaces the shorter copy."""
        self.last_read = now
        self.polls += 1
        for trace in traces:
            known = self._traces.get(trace.trace_id)
            if known is not None:
                if len(trace.spans) > len(known.spans):
                    self._traces[trace.trace_id] = trace
            elif len(self._traces) < MAX_TRACES:
                self._traces[trace.trace_id] = trace
            else:
                self.full = True

    def settled(self, now: float) -> list[Trace]:
        limit = (now - SETTLE_SECONDS) * 1_000_000
        return [t for t in self._traces.values() if (_start_us(t) or 0) <= limit]

    def pending(self, now: float) -> int:
        return len(self._traces) - len(self.settled(now))

    def take_new(self, settled: list[Trace]) -> tuple[list[Trace], int]:
        """Settled traces not shown before, oldest first: at most ``MAX_EVENTS``, and how many more there were."""
        fresh = sorted((t for t in settled if t.trace_id not in self._shown), key=lambda t: _start_us(t) or 0)
        self._shown.update(t.trace_id for t in fresh)
        return fresh[-MAX_EVENTS:], max(0, len(fresh) - MAX_EVENTS)

    def applications(self, read, now: float) -> dict:
        if self._applications is None or now - self._applications[0] > APPLICATIONS_TTL:
            self._applications = (now, read())
        return self._applications[1]


class LiveSessions:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: OrderedDict[str, LiveSession] = OrderedDict()

    def start(self, cluster_uid: str, now: float, namespace: str = "") -> LiveSession:
        session = LiveSession(cluster_uid, now, namespace)
        with self._lock:
            for other in self._sessions.values():
                other.running = False  # one live session at a time
            self._sessions[session.id] = session
            while len(self._sessions) > KEEP_SESSIONS:
                self._sessions.popitem(last=False)
        return session

    def get(self, session_id: str) -> LiveSession | None:
        with self._lock:
            return self._sessions.get(session_id)


def _event(trace: Trace, placed: dict[str, tuple], unlinked: set[str]) -> dict:
    start = _start_us(trace)
    key = placed.get(trace.trace_id)
    event = {"traceId": trace.trace_id, "at": _iso(start / 1_000_000) if start else None,
             "spans": len(trace.spans), "error": any(s.error for s in trace.spans)}
    if key:
        workflow, services = key
        event.update(workflow="/".join(workflow.key), namespace=workflow.namespace, entryService=workflow.entry_service,
                     operation=workflow.operation, services=services)
    else:
        event.update(workflow=None, reason="unlinked" if trace.trace_id in unlinked else "not-a-workflow")
    return event


def _not_found() -> dict:
    return workflow_routes._failure("LIVE_SESSION_UNKNOWN", "this live session is no longer kept; start again")


@router.post("/start")
def start(request: Request, namespace: str = "") -> dict:
    """Watch one application, or all applications for unscoped clients."""
    try:
        uid, applications = workflow_routes._read_applications(request)
        if namespace and namespace not in applications:
            return workflow_routes._failure("LIVE_UNKNOWN_APPLICATION", "Check the application namespace on Connect.")
    except IntegrationError as error:
        return workflow_routes._failure(error.code.value, error.message)
    session = request.app.state.live.start(uid, time.time(), namespace)
    return {"ok": True, "session": {"id": session.id, "startedAt": _iso(session.started), "running": True}}


@router.post("/{session_id}/stop")
def stop(session_id: str, request: Request) -> dict:
    session = request.app.state.live.get(session_id)
    if session is None:
        return _not_found()
    session.running = False
    return {"ok": True}


@router.get("/{session_id}")
def poll(session_id: str, request: Request) -> dict:
    """New requests since the last poll, and the workflows every request of the session falls into now."""
    s = request.app.state.settings
    session = request.app.state.live.get(session_id)
    if session is None:
        return _not_found()
    tracing = getattr(request.app.state, "tracing", None)
    if tracing is not None and session.running:
        tracing.touch()  # watching keeps tracing on
    with session.lock:  # two pages polling the same session must not interleave reads
        now = time.time()
        error = None
        try:
            applications = session.applications(lambda: workflow_routes._read_applications(request)[1], now)
            if session.running and not session.full:
                opener = workflow_routes.trace_opener(request)
                with opener() as source:
                    batch = source.read_traces(session.window_seconds(now), s.trace_max_services, s.trace_per_service)
                session.absorb(batch.traces, now)
            rejected = request.app.state.workflows.rejected(session.cluster_uid)
            saved = workflow_routes.saved_keys(request.app.state.workflows.all(), session.cluster_uid)
        except IntegrationError as failure:
            # The session keeps what it has; the page shows the error and asks again.
            error = {"code": failure.code.value, "message": failure.message}
            applications = session._applications[1] if session._applications else None
            rejected, saved = set(), set()
        except StoreError as failure:
            return workflow_routes._failure("WORKFLOWS_UNREADABLE", str(failure))
        if applications is None:
            return {"ok": False, "error": error}

        probes = workflow_routes.excluded_ids(request.app.state)
        settled = [t for t in session.settled(now) if t.trace_id not in probes]
        discovery = discover_workflows(settled, applications, required_share=s.workflow_required_share,
                                       min_requests=s.workflow_min_requests)
        # Resolve names against every application first so ambiguous spans stay unlinked.
        workflows = [w for w in discovery.workflows if not session.namespace or w.namespace == session.namespace]
        placed = {}
        for workflow in workflows:
            names = [o.service for o in workflow.services]
            for trace_id in workflow.trace_ids:
                placed[trace_id] = (workflow, names)
        if session.namespace:
            settled = [t for t in settled if t.trace_id in placed]
            applications = {n: v for n, v in applications.items() if n == session.namespace}
        fresh, dropped = session.take_new(settled)
        unmatched = [] if session.namespace else discovery.unlinked
        unlinked = {t for u in unmatched for t in u.trace_ids}
        return {
            "ok": True,
            "error": error,
            "session": {"id": session.id, "startedAt": _iso(session.started), "running": session.running,
                        "full": session.full, "traces": len(settled), "pending": session.pending(now),
                        "polls": session.polls, "maxTraces": MAX_TRACES},
            "events": [_event(t, placed, unlinked) for t in fresh],
            "droppedEvents": dropped,
            "minRequests": s.workflow_min_requests,
            "requiredShare": s.workflow_required_share,
            "workflows": [workflow_routes.observed_to_dict(w, saved, rejected) for w in workflows],
            "unlinked": [{"traceService": u.trace_service, "operation": u.operation, "requests": u.requests,
                          "namespaces": list(u.namespaces)} for u in unmatched],
            "applications": [{"namespace": n, "services": [{"name": x.name, "ports": list(x.ports)} for x in v]}
                             for n, v in applications.items()],
        }

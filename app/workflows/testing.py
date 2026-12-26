"""Test a workflow: send a few requests to its entry and see which of its services the traces show.

Each request carries its own W3C ``traceparent`` (sampled), so the trace it starts can be read back by ID
instead of guessed from timing. Requests go only through the API server's Service proxy, to the entry the
workflow declares (a Service and TCP port of its application, checked again now). Nothing runs in the
background after the requests: each status read asks Jaeger for those trace IDs again, because spans
arrive late.

A service is ticked only when a trace of these requests shows it. With no trace at all the answer says the
services were not observed, never that they work: an application that sends no traces cannot be checked.
An HTTP status says only how the entry answered.
"""

import secrets
import threading
import time
from collections import Counter
from collections.abc import Callable

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.engine.workflow_discovery.compose import CompositionError, expand
from app.integrations.kubernetes.client import open_client
from app.integrations.status import IntegrationError
from app.integrations.traces.matcher import match_services
from app.workflows import routes as workflow_routes

MAX_REQUESTS = 20
INTERVAL_SECONDS = 0.3
KEEP_RUNS = 20

router = APIRouter(prefix="/api/workflows")


class PlannedTest(BaseModel):
    count: int = 5


def traceparent() -> tuple[str, str]:
    """A fresh trace ID and the sampled ``traceparent`` header that starts that trace."""
    trace_id, span_id = secrets.token_hex(16), secrets.token_hex(8)
    return trace_id, f"00-{trace_id}-{span_id}-01"


class WorkflowTest:
    def __init__(self, workflow_id: str, count: int) -> None:
        self.workflow_id = workflow_id
        self.count = count
        self.sent: list[tuple[str, int]] = []
        """(trace ID, HTTP status) of each request sent."""
        self.state = "running"
        self.error: str | None = None
        self.started = time.time()

    def run(self, send: Callable[[dict[str, str]], int], sleep: Callable[[float], None] = time.sleep) -> None:
        try:
            for index in range(self.count):
                trace_id, header = traceparent()
                self.sent.append((trace_id, send({"traceparent": header})))
                if index + 1 < self.count:
                    sleep(INTERVAL_SECONDS)
            self.state = "done"
        except IntegrationError as error:
            self.error, self.state = error.message, "failed"


class WorkflowTests:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, WorkflowTest] = {}

    def begin(self, workflow_id: str, count: int) -> WorkflowTest | None:
        """A new test, or ``None`` while any test is still sending."""
        with self._lock:
            if any(r.state == "running" for r in self._runs.values()):
                return None
            self._runs.pop(workflow_id, None)
            while len(self._runs) >= KEEP_RUNS:
                self._runs.pop(next(iter(self._runs)))
            self._runs[workflow_id] = run = WorkflowTest(workflow_id, count)
            return run

    def get(self, workflow_id: str) -> WorkflowTest | None:
        with self._lock:
            return self._runs.get(workflow_id)


def _find(request: Request, workflow_id: str):
    workflows = request.app.state.workflows.all()
    workflow = next((w for w in workflows if w.id == workflow_id), None)
    return workflow, workflows


@router.post("/{workflow_id}/test")
def start_test(workflow_id: str, plan: PlannedTest, request: Request) -> dict:
    settings = request.app.state.settings
    if not settings.allow_settings_writes:
        return workflow_routes._failure("WRITES_DISABLED", "a workflow can be tested only inside Docker Desktop")
    if not 1 <= plan.count <= MAX_REQUESTS:
        return workflow_routes._failure("TEST_INVALID", f"send 1 to {MAX_REQUESTS} requests")
    try:
        workflow, _ = _find(request, workflow_id)
        if workflow is None:
            return workflow_routes._failure("WORKFLOW_NOT_FOUND", "that workflow no longer exists")
        entry = workflow.entry
        if entry is None:
            return workflow_routes._failure("WORKFLOW_NO_ENTRY", "say where this workflow starts (service, port and path) first")
        uid, applications = workflow_routes._read_applications(request)
    except IntegrationError as error:
        return workflow_routes._failure(error.code.value, error.message)
    if uid != workflow.cluster_uid:
        return workflow_routes._failure("CLUSTER_CHANGED", "this workflow belongs to another cluster")
    service = next((s for s in applications.get(workflow.namespace, []) if s.name == entry.service), None)
    if service is None or entry.port not in service.ports:
        return workflow_routes._failure("WORKFLOW_ENTRY_GONE", f"{entry.service}:{entry.port} is no longer in {workflow.namespace}")
    run = request.app.state.workflow_tests.begin(workflow_id, plan.count)
    if run is None:
        return workflow_routes._failure("TEST_BUSY", "another workflow test is still sending")
    opener = getattr(request.app.state, "open_cluster", None) or (lambda: open_client(settings))

    def work() -> None:
        try:
            with opener() as kube:
                def send(headers: dict[str, str]) -> int:
                    for path in entry.first:
                        kube.proxy_get(workflow.namespace, entry.service, entry.port, path)
                    return kube.proxy_get(workflow.namespace, entry.service, entry.port, entry.path, headers)
                run.run(send)
        except IntegrationError as error:
            run.error, run.state = error.message, "failed"
        except Exception as error:  # noqa: BLE001 - the page must hear about any failure, not wait forever
            run.error, run.state = str(error) or type(error).__name__, "failed"

    threading.Thread(target=work, name=f"workflow-test-{workflow_id[:8]}", daemon=True).start()
    return {"ok": True, "test": {"state": run.state, "count": run.count, "sent": 0}}


@router.get("/{workflow_id}/test")
def test_status(workflow_id: str, request: Request) -> dict:
    """The test's requests and, per service the workflow needs, how many of their traces showed it."""
    run = request.app.state.workflow_tests.get(workflow_id)
    if run is None:
        return {"ok": True, "test": None}
    sent = list(run.sent)
    answer = {"state": run.state, "count": run.count, "sent": len(sent), "error": run.error,
              "statuses": dict(Counter(str(status) for _, status in sent)),
              "traced": 0, "services": [], "traceError": None}
    try:
        workflow, workflows = _find(request, workflow_id)
        if workflow is None:
            return workflow_routes._failure("WORKFLOW_NOT_FOUND", "that workflow no longer exists")
        by_id = {w.id: w for w in workflows if w.cluster_uid == workflow.cluster_uid and w.namespace == workflow.namespace}
        expanded = expand(workflow, by_id)
        _, applications = workflow_routes._read_applications(request)
        services = applications.get(workflow.namespace, [])
        traces = []
        with workflow_routes.trace_opener(request)() as source:
            for trace_id, _ in sent:
                trace = source.read_trace(trace_id)
                if trace is not None:
                    traces.append(trace)
            names = sorted({s.service for t in traces for s in t.spans})
        link = match_services(names, services)
        seen = Counter()
        for trace in traces:
            in_trace = {s.service for s in trace.spans}
            for (namespace, name), trace_name in link.items():
                if namespace == workflow.namespace and trace_name in in_trace:
                    seen[name] += 1
        answer["traced"] = len(traces)
        answer["services"] = [{"service": e.service, "role": e.role, "via": list(e.via), "seenIn": seen[e.service]}
                              for e in expanded]
    except CompositionError as error:
        return workflow_routes._failure(error.code, error.message)
    except IntegrationError as error:
        answer["traceError"] = {"code": error.code.value, "message": error.message}
    return {"ok": True, "test": answer}

"""Test traffic: send GET requests to a Service of the connected application, so it produces traces to watch.

Requests go through the API server's Service proxy, so they reach only Services of an application the
cluster has, on a port that Service declares; no other address can be named. The page chooses the
application, Service, port, path and count; the backend checks each against what it has just read from the
cluster. One run at a time, on a worker thread, bounded by ``MAX_REQUESTS`` and stoppable. The requests are
real traffic to the application: a workflow found from them reflects the paths tested, not real users.
Each request carries its own sampled W3C ``traceparent``: a mesh proxy traces only requests that carry one.
"""

import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable

from fastapi import APIRouter, Request
from pydantic import BaseModel

from extension_v2.integrations.kubernetes.client import open_client
from extension_v2.integrations.status import IntegrationError
from extension_v2.workflows import routes as workflow_routes
from extension_v2.workflows.testing import traceparent

MAX_REQUESTS = 500
INTERVAL_SECONDS = 0.2
"""Between requests: gentle on the application, and the requests arrive one by one in the live view."""

router = APIRouter(prefix="/api/workflows/traffic")


class TrafficPlan(BaseModel):
    namespace: str
    service: str
    port: int
    path: str
    count: int


check_path = workflow_routes.check_path


class TrafficRun:
    def __init__(self, plan: TrafficPlan) -> None:
        self.id = uuid.uuid4().hex
        self.plan = plan
        self.sent = 0
        self.statuses: Counter[str] = Counter()
        self.error: str | None = None
        self.state = "running"
        self.stop_requested = False

    def to_dict(self) -> dict:
        p = self.plan
        return {"id": self.id, "state": self.state, "sent": self.sent, "count": p.count,
                "target": f"{p.service}:{p.port}{p.path}", "namespace": p.namespace,
                "statuses": dict(self.statuses), "error": self.error}

    def run(self, send: Callable[[], int], sleep: Callable[[float], None] = time.sleep) -> None:
        try:
            for index in range(self.plan.count):
                if self.stop_requested:
                    self.state = "stopped"
                    return
                status = send()
                self.sent += 1
                self.statuses[str(status)] += 1
                if index + 1 < self.plan.count:
                    sleep(INTERVAL_SECONDS)
            self.state = "done"
        except IntegrationError as error:
            self.error, self.state = error.message, "failed"


class TrafficRuns:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.current: TrafficRun | None = None

    def begin(self, plan: TrafficPlan) -> TrafficRun | None:
        """A new run, or ``None`` while another one is still sending."""
        with self._lock:
            if self.current and self.current.state == "running":
                return None
            self.current = TrafficRun(plan)
            return self.current


@router.post("")
def start_traffic(plan: TrafficPlan, request: Request) -> dict:
    settings = request.app.state.settings
    if not settings.allow_settings_writes:
        return workflow_routes._failure("WRITES_DISABLED", "test traffic can be sent only inside Docker Desktop")
    if not 1 <= plan.count <= MAX_REQUESTS:
        return workflow_routes._failure("TRAFFIC_INVALID", f"send 1 to {MAX_REQUESTS} requests")
    refused = check_path(plan.path)
    if refused:
        return workflow_routes._failure("TRAFFIC_INVALID", refused)
    try:
        _, applications = workflow_routes._read_applications(request)
    except IntegrationError as error:
        return workflow_routes._failure(error.code.value, error.message)
    service = next((s for s in applications.get(plan.namespace, []) if s.name == plan.service), None)
    if service is None:
        return workflow_routes._failure("TRAFFIC_INVALID", f"{plan.namespace} has no application Service {plan.service!r}")
    if plan.port not in service.ports:
        return workflow_routes._failure("TRAFFIC_INVALID", f"{plan.service} does not declare TCP port {plan.port}")
    explore = getattr(request.app.state, "explore", None)
    if explore and explore.current and explore.current.running:
        return workflow_routes._failure("TRAFFIC_BUSY", "the application is being explored; stop it first")
    run = request.app.state.traffic.begin(plan)
    if run is None:
        return workflow_routes._failure("TRAFFIC_BUSY", "test traffic is already being sent; stop it first")
    opener = getattr(request.app.state, "open_cluster", None) or (lambda: open_client(settings))
    tracing = getattr(request.app.state, "tracing", None)

    def send(kube) -> int:
        if tracing is not None:
            tracing.touch()
        return kube.proxy_get(plan.namespace, plan.service, plan.port, plan.path, {"traceparent": traceparent()[1]})

    def work() -> None:
        try:
            with opener() as kube:
                run.run(lambda: send(kube))
        except IntegrationError as error:
            run.error, run.state = error.message, "failed"
        except Exception as error:  # noqa: BLE001 - the page must hear about any failure, not wait forever
            run.error, run.state = str(error) or type(error).__name__, "failed"

    threading.Thread(target=work, name=f"traffic-{run.id[:8]}", daemon=True).start()
    return {"ok": True, "run": run.to_dict()}


@router.get("")
def traffic_status(request: Request) -> dict:
    run = request.app.state.traffic.current
    return {"ok": True, "run": run.to_dict() if run else None}


@router.post("/stop")
def stop_traffic(request: Request) -> dict:
    run = request.app.state.traffic.current
    if run is not None:
        run.stop_requested = True
    return {"ok": True}

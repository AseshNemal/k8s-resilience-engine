"""Explore: find an application's pages by itself and walk through them, so live discovery has requests to
group without the user naming a Service, port or path.

1. Probe: one GET ``/`` to every TCP port of every Service of the application.
2. Entry: a Service is an entry when its ``/`` answered 2xx with HTML and no probe trace shows another
   Service of the application calling it (internal APIs answer JSON or 404, or are called by the entry).
3. Crawl: from each entry, links (``<a href>``) to the same Service are followed breadth first, up to
   ``MAX_PAGES`` pages. Links that sign out or delete, and static files, are skipped.
4. Journeys: every page found is requested ``rounds`` times in turn, ``INTERVAL_SECONDS`` apart, within
   ``MAX_REQUESTS``.

Every request is a GET through the API server's Service proxy and carries its own sampled ``traceparent``,
so a meshed application reports it. Probe and crawl requests are not journeys: their trace IDs are kept in
``probe_ids`` and live discovery leaves them out. The workflows found reflect the pages a crawler can reach
by links, not what real users do; forms and scripts are not followed.
"""

import html
import re
import threading
import time
import uuid
from collections import Counter, deque
from collections.abc import Callable
from urllib.parse import urljoin, urlsplit

from fastapi import APIRouter, Request
from pydantic import BaseModel

from extension_v2.integrations.kubernetes.client import open_client
from extension_v2.integrations.status import IntegrationError
from extension_v2.workflows import routes as workflow_routes
from extension_v2.workflows.testing import traceparent

MAX_PAGES = 20
MAX_REQUESTS = 500
MAX_ROUNDS = 25
INTERVAL_SECONDS = 0.2
SETTLE_SECONDS = 6.0
"""After the probes, spans need this long to reach Jaeger before their traces show who calls whom."""
HREF = re.compile(r"""<a\s[^>]*?href\s*=\s*["']([^"'#]+)""", re.IGNORECASE)
SKIP_WORDS = re.compile(r"logout|log-out|signout|sign-out|delete|remove|destroy", re.IGNORECASE)
STATIC = re.compile(r"\.(css|js|mjs|map|png|jpe?g|gif|svg|ico|webp|woff2?|ttf|eot|pdf|zip)$", re.IGNORECASE)

router = APIRouter(prefix="/api/workflows/explore")


class ExplorePlan(BaseModel):
    namespace: str
    rounds: int = 10


def proxy_prefix(namespace: str, service: str, port: int) -> str:
    return f"/api/v1/namespaces/{namespace}/services/{service}:{port}/proxy"


def links(page: str, current: str, prefix: str) -> list[str]:
    """Paths of the same Service that ``page`` links to, in page order. The API server's proxy rewrites
    absolute links to start with its own prefix, which is removed."""
    found = []
    for raw in HREF.findall(page):
        href = html.unescape(raw.strip())
        if href.startswith(("javascript:", "mailto:", "tel:", "data:")):
            continue
        parts = urlsplit(href)
        if parts.scheme or parts.netloc:
            continue  # another host, or a full URL the proxy did not rewrite
        target = urljoin(current, href)
        if target.startswith(prefix):
            target = target[len(prefix):] or "/"
        parts = urlsplit(target)
        path = parts.path or "/"
        if STATIC.search(path) or SKIP_WORDS.search(target) or workflow_routes.check_path(path):
            continue
        target = path + (f"?{parts.query}" if parts.query else "")
        if target not in found:
            found.append(target)
    return found


class ExploreRun:
    def __init__(self, plan: ExplorePlan) -> None:
        self.id = uuid.uuid4().hex
        self.plan = plan
        self.phase = "probe"
        """probe, crawl, journeys, done, stopped or failed."""
        self.entries: list[dict] = []
        self.pages: list[dict] = []
        self.sent = 0
        self.planned = 0
        self.statuses: Counter[str] = Counter()
        self.probe_ids: set[str] = set()
        self.error: str | None = None
        self.stop_requested = False

    @property
    def running(self) -> bool:
        return self.phase in ("probe", "crawl", "journeys")

    def to_dict(self) -> dict:
        return {"id": self.id, "namespace": self.plan.namespace, "phase": self.phase, "entries": self.entries,
                "pages": self.pages, "sent": self.sent, "planned": self.planned, "statuses": dict(self.statuses),
                "error": self.error}

    def run(self, services: list, fetch: Callable[[str, int, str, dict], tuple[int, str, str]],
            callees: Callable[[set[str]], set[str]], sleep: Callable[[float], None] = time.sleep) -> None:
        """``services``: (name, ports) of the application. ``callees``: Service names that the traces of
        these probe IDs show being called by another Service of the application."""
        namespace = self.plan.namespace

        def get(service: str, port: int, path: str, probe: bool) -> tuple[int, str, str]:
            trace_id, header = traceparent()
            if probe:
                self.probe_ids.add(trace_id)
            status, kind, body = fetch(service, port, path, {"traceparent": header})
            self.sent += 1
            self.statuses[str(status)] += 1
            return status, kind, body

        html_roots = []
        for name, ports in services:
            for port in ports:
                if self.stop_requested:
                    self.phase = "stopped"
                    return
                status, kind, body = get(name, port, "/", probe=True)
                if 200 <= status < 300 and "html" in kind.lower():
                    html_roots.append((name, port, body))
        if html_roots:
            sleep(SETTLE_SECONDS)
        called = callees(self.probe_ids) if html_roots else set()
        roots = [(n, p, b) for n, p, b in html_roots if n not in called]
        self.entries = [{"service": n, "port": p} for n, p, _ in roots]
        if not roots:
            self.phase, self.error = "done", "no Service answered a web page at /; send test traffic to a path you know"
            return

        self.phase = "crawl"
        for name, port, body in roots:
            prefix = proxy_prefix(namespace, name, port)
            seen, queue = ["/"], deque(links(body, "/", prefix))
            self.pages.append({"service": name, "port": port, "path": "/"})
            while queue and len(self.pages) < MAX_PAGES:
                if self.stop_requested:
                    self.phase = "stopped"
                    return
                path = queue.popleft()
                if path in seen:
                    continue
                seen.append(path)
                status, kind, page = get(name, port, path, probe=True)
                if 200 <= status < 400:
                    self.pages.append({"service": name, "port": port, "path": path})
                    if "html" in kind.lower():
                        queue.extend(p for p in links(page, path, prefix) if p not in seen)
                sleep(INTERVAL_SECONDS)

        self.phase = "journeys"
        rounds = max(1, min(self.plan.rounds, MAX_ROUNDS))
        self.planned = min(len(self.pages) * rounds, MAX_REQUESTS)
        done = 0
        for _ in range(rounds):
            for page in self.pages:
                if done >= self.planned:
                    break
                if self.stop_requested:
                    self.phase = "stopped"
                    return
                get(page["service"], page["port"], page["path"], probe=False)
                done += 1
                sleep(INTERVAL_SECONDS)
        self.phase = "done"


class ExploreRuns:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.current: ExploreRun | None = None
        self.probe_ids: set[str] = set()
        """Probe and crawl trace IDs of every run since the backend started: never journeys."""

    def begin(self, plan: ExplorePlan) -> ExploreRun | None:
        with self._lock:
            if self.current and self.current.running:
                return None
            self.current = ExploreRun(plan)
            return self.current


def _callees(request: Request, namespace: str, names: set[str]) -> Callable[[set[str]], set[str]]:
    def find(trace_ids: set[str]) -> set[str]:
        labels = {f"{n}.{namespace}": n for n in names} | {n: n for n in names}
        called: set[str] = set()
        try:
            with workflow_routes.trace_opener(request)() as source:
                for trace_id in trace_ids:
                    trace = source.read_trace(trace_id)
                    if trace is None:
                        continue
                    by_id = {s.span_id: labels.get(s.service) for s in trace.spans}
                    called |= {labels[s.service] for s in trace.spans if labels.get(s.service)
                               and s.parent_id in by_id and by_id[s.parent_id] not in (None, labels[s.service])}
        except IntegrationError:
            return set()  # without traces every HTML root is an entry
        return called
    return find


@router.post("")
def start_explore(plan: ExplorePlan, request: Request) -> dict:
    state = request.app.state
    if not state.settings.allow_settings_writes:
        return workflow_routes._failure("WRITES_DISABLED", "exploring can be started only inside Docker Desktop")
    traffic = state.traffic.current
    if traffic and traffic.state == "running":
        return workflow_routes._failure("TRAFFIC_BUSY", "test traffic is being sent; stop it first")
    try:
        _, applications = workflow_routes._read_applications(request)
    except IntegrationError as error:
        return workflow_routes._failure(error.code.value, error.message)
    services = applications.get(plan.namespace)
    if not services:
        return workflow_routes._failure("EXPLORE_INVALID", f"{plan.namespace!r} is not an application of this cluster")
    run = state.explore.begin(plan)
    if run is None:
        return workflow_routes._failure("EXPLORE_BUSY", "the application is already being explored")
    opener = getattr(state, "open_cluster", None) or (lambda: open_client(state.settings))
    targets = [(s.name, list(s.ports)) for s in sorted(services, key=lambda s: s.name)]
    find_callees = _callees(request, plan.namespace, {s.name for s in services})
    tracing = getattr(state, "tracing", None)

    def work() -> None:
        try:
            with opener() as kube:
                def fetch(service: str, port: int, path: str, headers: dict) -> tuple[int, str, str]:
                    if tracing is not None:
                        tracing.touch()
                    return kube.proxy_fetch(plan.namespace, service, port, path, headers)
                run.run(targets, fetch, find_callees)
        except IntegrationError as error:
            run.error, run.phase = error.message, "failed"
        except Exception as error:  # noqa: BLE001 - the page must hear about any failure, not wait forever
            run.error, run.phase = str(error) or type(error).__name__, "failed"
        finally:
            state.explore.probe_ids |= run.probe_ids

    threading.Thread(target=work, name=f"explore-{run.id[:8]}", daemon=True).start()
    return {"ok": True, "run": run.to_dict()}


@router.get("")
def explore_status(request: Request) -> dict:
    run = request.app.state.explore.current
    return {"ok": True, "run": run.to_dict() if run else None}


@router.post("/stop")
def stop_explore(request: Request) -> dict:
    run = request.app.state.explore.current
    if run is not None:
        run.stop_requested = True
    return {"ok": True}

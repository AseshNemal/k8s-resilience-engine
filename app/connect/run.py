"""A connection run: the checks executed in order on a background thread, one run at a time.

State is kept in memory, so a page that reloads sees the same run; a backend restart starts empty.
"""

import threading
import uuid
from datetime import datetime, timezone
from typing import Callable

from app.config import Settings
from app.connect.checks import CHECKS, CheckResult, CheckStatus, Context, describe_applications, workers
from app.integrations.kubernetes import kubeconfig
from app.integrations.kubernetes.client import KubernetesClient, open_client
from app.integrations.status import IntegrationError
from app.integrations.traces.jaeger import JaegerTraceSource


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ConnectionRun:
    def __init__(self, context: str | None) -> None:
        self.context = context
        """The selected cluster's name in the kubeconfig, known even when the cluster does not answer."""
        self.id = uuid.uuid4().hex
        self.started_at = _now()
        self.finished_at: str | None = None
        self.checks = [{"id": id_, "title": title, "status": CheckStatus.PENDING.value, "detail": None, "items": [], "facts": {}}
                       for id_, title, _, _ in CHECKS]
        self.workers: list[dict] = []
        self.applications: list[dict] = []

    @property
    def running(self) -> bool:
        return self.finished_at is None

    def snapshot(self) -> dict:
        return {
            "id": self.id,
            "context": self.context,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "running": self.running,
            "checks": [dict(check, items=list(check["items"]), facts=dict(check["facts"])) for check in self.checks],
            "workers": self.workers,
            "applications": self.applications,
        }


class Runner:
    def __init__(
        self,
        settings: Settings,
        open_cluster: Callable[[], KubernetesClient] | None = None,
        open_traces: Callable[[], JaegerTraceSource] | None = None,
    ) -> None:
        self._settings = settings
        self._open_cluster = open_cluster or (lambda: open_client(settings))
        self._open_traces = open_traces or (lambda: JaegerTraceSource(settings.jaeger_url, settings.request_timeout))
        self._lock = threading.Lock()
        self._runs: dict[str, ConnectionRun] = {}
        self._latest: ConnectionRun | None = None

    def start(self, *, background: bool = True) -> dict:
        """Start a run, or return the one already running."""
        with self._lock:
            if self._latest and self._latest.running:
                return self._latest.snapshot()
            run = ConnectionRun(kubeconfig.current_context(self._settings.kubeconfig))
            self._runs = {run.id: run}  # only the latest run is kept
            self._latest = run
        if background:
            threading.Thread(target=self._execute, args=(run,), daemon=True).start()
        else:
            self._execute(run)
        return self.get(run.id)

    def get(self, run_id: str) -> dict | None:
        with self._lock:
            run = self._runs.get(run_id)
            return run.snapshot() if run else None

    def latest(self) -> dict | None:
        with self._lock:
            return self._latest.snapshot() if self._latest else None

    def _update(self, run: ConnectionRun, index: int, status: CheckStatus, detail: str | None, items: list[str],
                facts: dict | None = None) -> None:
        with self._lock:
            run.checks[index].update(status=status.value, detail=detail, items=items, facts=facts or {})

    def _execute(self, run: ConnectionRun) -> None:
        ctx = Context(self._settings, self._open_cluster, self._open_traces)
        passed: set[str] = set()
        applications: list[dict] = []
        try:
            for index, (id_, title, check, needs) in enumerate(CHECKS):
                blocked = [t for i, t, _, _ in CHECKS if i in needs and i not in passed]
                if blocked:
                    self._update(run, index, CheckStatus.SKIPPED, f"needs {', '.join(blocked)}", [])
                    continue
                self._update(run, index, CheckStatus.RUNNING, None, [])
                try:
                    result = check(ctx)
                except IntegrationError as error:
                    result = CheckResult(CheckStatus.FAILED, error.message, facts={"code": error.code.value})
                except Exception as error:  # an unexpected failure ends this check, not the run
                    result = CheckResult(CheckStatus.FAILED, f"unexpected error ({type(error).__name__})")
                if result.usable and result.status in (CheckStatus.OK, CheckStatus.WARNING):
                    passed.add(id_)
                self._update(run, index, result.status, result.detail, result.items, result.facts)
            applications = describe_applications(ctx)
        finally:
            if ctx.kube:
                ctx.kube.close()
            with self._lock:
                run.workers, run.applications = workers(ctx), applications
                run.finished_at = _now()

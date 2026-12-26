"""Requests to an application's workflows during a trial: which ones, and sending them.

A workflow's request is its saved entry, or, for an observed workflow without one, the ``GET`` operation it was
found by. Requests go through the API server's Service proxy, only to a Service and TCP port the application has
now. They are real traffic: a ``GET`` that changes something in the application changes it here too.
"""

from collections.abc import Callable, Sequence
from concurrent.futures import Executor, Future

from app.engine.validation.measurement import ANSWER_SECONDS, INTERVAL_SECONDS, MAX_REQUESTS, answered
from app.engine.workflow_discovery.model import Entry, Workflow
from app.integrations.kubernetes.client import KubernetesClient
from app.integrations.kubernetes.models import Service
from app.integrations.status import IntegrationError
from app.workflows.routes import check_path


def _found_by(workflow: Workflow, ports: tuple[int, ...]) -> Entry | None:
    evidence = workflow.evidence or {}
    method, _, path = evidence.get("operation", "").partition(" ")
    if method != "GET" or len(ports) != 1 or check_path(path) or "{" in path:
        return None
    return Entry(evidence["entryService"], ports[0], path)


def requests_for(workflows: Sequence[Workflow], services: Sequence[Service]) -> list[dict]:
    """One row per workflow; ``paths`` is empty when there is no request to send, and ``reason`` says why."""
    ports = {s.name: s.ports for s in services}
    rows = []
    for w in workflows:
        service = w.entry.service if w.entry else (w.evidence or {}).get("entryService")
        entry = w.entry or _found_by(w, ports.get(service, ()))
        reason = None
        if entry is None:
            reason = "no request is set"
        elif entry.port not in ports.get(entry.service, ()):
            reason, entry = f"{entry.service}:{entry.port} is no longer in {w.namespace}", None
        rows.append({"workflow": w.id, "name": w.name, "service": service, "ports": list(ports.get(service, ())),
                     "port": entry.port if entry else None, "paths": [*entry.first, entry.path] if entry else [],
                     "saved": w.entry is not None, "reason": reason})
    return rows


def send(kube: KubernetesClient, namespace: str, request: dict) -> int | None:
    """Every path in order; the status of the first that failed, else of the last. ``None``: could not be sent."""
    status = None
    for path in request["paths"]:
        try:
            status = kube.proxy_get(namespace, request["service"], request["port"], path, answer_within=ANSWER_SECONDS)
        except IntegrationError:
            return None
        if not answered(status):
            break
    return status


class Sender:
    """Keeps one request per workflow going while a trial is watched. A slow workflow does not delay the others."""

    def __init__(self, open_cluster: Callable[[], KubernetesClient], cluster_uid: str, pool: Executor,
                 clock: Callable[[], float], record: Callable[[str, float, float, int | None], None]) -> None:
        self._open, self._uid, self._pool, self._clock, self._record = open_cluster, cluster_uid, pool, clock, record
        self._kube: KubernetesClient | None = None
        self._flight: dict[str, Future] = {}
        self._sent: dict[str, tuple[float, int]] = {}

    def tick(self, namespace: str, requests: Sequence[dict]) -> None:
        """Send what is due. Called about once a second."""
        if not self._connected():
            return
        now = self._clock()
        for request in requests:
            key = request["workflow"]
            last, count = self._sent.get(key, (float("-inf"), 0))
            waiting = key in self._flight and not self._flight[key].done()
            if waiting or now - last < INTERVAL_SECONDS or count >= MAX_REQUESTS:
                continue
            self._sent[key] = (now, count + 1)
            self._flight[key] = self._pool.submit(self._one, self._kube, namespace, request)

    def _connected(self) -> bool:
        """The credential can change during a trial, so a new client is used only for the trial's own cluster."""
        if self._kube:
            return True
        kube = None
        try:
            kube = self._open()
            if kube.cluster_uid() == self._uid:
                self._kube = kube
        except IntegrationError:
            pass
        if kube and not self._kube:
            kube.close()
        return self._kube is not None

    def _one(self, kube: KubernetesClient, namespace: str, request: dict) -> None:
        started = self._clock()
        status = send(kube, namespace, request)
        self._record(request["workflow"], started, self._clock(), status)

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)
        if self._kube:
            self._kube.close()

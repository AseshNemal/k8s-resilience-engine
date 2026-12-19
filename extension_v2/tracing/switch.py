"""On-Demand Mesh Tracing: the engine turns tracing on for one application while the user watches, and off
again afterwards, so nothing runs in the cluster when nobody is looking.

On: Gateway API route kinds and Linkerd's kinds that are missing are added (kinds the cluster already has
are left alone and never removed); Linkerd's control plane and a trace collector are applied with
certificates made for this turn; once they are ready the application's namespace is marked for injection
and its Deployments are restarted one rollout each, so every pod gets a proxy that reports spans.

Off: the mark is removed and the Deployments restarted again (their pods come back without a proxy), the
admission webhooks are deleted so no pod creation waits on them, and the control plane and collector are
scaled to zero. Nothing of it runs any more; the next On is faster. Remove: Off, then every object this
switch applied, and the kinds it added.

Off also happens by itself after ``idle_seconds`` with no watching, sending or exploring (a safety net for
a closed window). One operation at a time; each runs on a worker thread and reports its steps.

Limitations: only Deployments are restarted (a StatefulSet or DaemonSet keeps its pods unmeshed); a cluster
that already runs a service mesh is refused rather than changed.
"""

import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from extension_v2.integrations.kubernetes.client import KubernetesClient, doc_path, object_path
from extension_v2.integrations.status import IntegrationError
from extension_v2.tracing import certs, manifests

INJECT = "linkerd.io/inject"
RESTARTED_AT = "kubectl.kubernetes.io/restartedAt"
READY_TIMEOUT = 360.0
POLL_SECONDS = 3.0
MESH_CHECK_SECONDS = 30.0
MESH_MARKERS = (("istio-system", "istiod"),)
"""Deployments that mean another service mesh already runs: changing that cluster is refused."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Step:
    id: str
    label: str
    state: str = "waiting"
    """waiting, running, done, failed or skipped."""
    detail: str | None = None


@dataclass
class Operation:
    kind: str
    """on, off or remove."""
    namespace: str | None
    cluster_uid: str
    reason: str = "user"
    """user or idle."""
    steps: list[Step] = field(default_factory=list)
    state: str = "running"
    error: str | None = None
    started: str = field(default_factory=_now_iso)


class StateFile:
    """Per cluster UID: consent, the namespace being traced and the kinds this switch added."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.Lock()

    def read(self, uid: str) -> dict:
        with self._lock:
            return dict(self._all().get(uid, {}))

    def update(self, uid: str, **changes) -> dict:
        with self._lock:
            data = self._all()
            entry = {**data.get(uid, {}), **changes}
            data[uid] = entry
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            temporary = f"{self.path}.tmp"
            with open(temporary, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2)
            os.replace(temporary, self.path)
            return dict(entry)

    def _all(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}


class TraceSwitch:
    def __init__(self, open_cluster: Callable[[], KubernetesClient], state_file: str, otlp_endpoint: str,
                 idle_seconds: float, *, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time, ready_timeout: float = READY_TIMEOUT) -> None:
        self._open = open_cluster
        self.state = StateFile(state_file)
        self.otlp_endpoint = otlp_endpoint
        self.idle_seconds = idle_seconds
        self._sleep, self._clock, self._ready_timeout = sleep, clock, ready_timeout
        self._lock = threading.Lock()
        self.operation: Operation | None = None
        self.last_activity = clock()

    # ---- what the page asks ----

    def status(self, uid: str) -> dict:
        saved = self.state.read(uid)
        op = self.operation if self.operation and self.operation.cluster_uid == uid else None
        busy = op is not None and op.state == "running"
        if busy:
            state = {"on": "turning-on", "off": "turning-off", "remove": "removing"}[op.kind]
        elif op is not None and op.state == "failed":
            state = "failed"
        else:
            state = "on" if saved.get("tracing") == "on" else "off"
        idle_left = None
        if state == "on":
            idle_left = max(0, int(self.idle_seconds - (self._clock() - self.last_activity)))
        return {
            "state": state, "namespace": saved.get("namespace"), "consented": bool(saved.get("consentedAt")),
            "installed": bool(saved.get("installed")), "idleSecondsLeft": idle_left,
            "idleLimitSeconds": int(self.idle_seconds),
            "operation": None if op is None else {
                "kind": op.kind, "state": op.state, "reason": op.reason, "error": op.error, "started": op.started,
                "steps": [{"id": s.id, "label": s.label, "state": s.state, "detail": s.detail} for s in op.steps]},
        }

    def touch(self) -> None:
        """Watching, sending or exploring keeps tracing on."""
        self.last_activity = self._clock()

    def consent(self, uid: str) -> None:
        self.state.update(uid, consentedAt=_now_iso())

    def begin(self, kind: str, uid: str, namespace: str | None = None, reason: str = "user") -> Operation | None:
        """Start an operation on a worker thread, or ``None`` while another one runs."""
        with self._lock:
            if self.operation and self.operation.state == "running":
                return None
            op = Operation(kind, namespace, uid, reason)
            op.steps = [Step(i, label) for i, label in PLANS[kind]]
            self.operation = op
        self.touch()
        threading.Thread(target=self._run, args=(op,), name=f"tracing-{kind}", daemon=True).start()
        return op

    def check_idle(self) -> None:
        """Turn tracing off when nobody has watched, sent or explored for ``idle_seconds``."""
        if self._clock() - self.last_activity < self.idle_seconds:
            return
        if self.operation and self.operation.state == "running":
            return
        for uid, entry in self._clusters_on():
            self.begin("off", uid, entry.get("namespace"), reason="idle")
            return

    def _clusters_on(self) -> list[tuple[str, dict]]:
        with self.state._lock:
            data = self.state._all()
        return [(uid, entry) for uid, entry in data.items() if entry.get("tracing") == "on"]

    # ---- the work ----

    def _run(self, op: Operation) -> None:
        try:
            with self._open() as kube:
                if kube.cluster_uid() != op.cluster_uid:
                    raise _Refused("the connected cluster changed; connect the cluster this was started on")
                getattr(self, f"_{op.kind}")(op, kube)
            op.state = "done"
        except _Refused as refused:
            op.error, op.state = str(refused), "failed"
            self._fail_running(op, str(refused))
        except IntegrationError as error:
            op.error, op.state = error.message, "failed"
            self._fail_running(op, error.message)
        except Exception as error:  # noqa: BLE001 - the page must hear about any failure
            op.error, op.state = str(error) or type(error).__name__, "failed"
            self._fail_running(op, op.error)

    @staticmethod
    def _fail_running(op: Operation, message: str) -> None:
        for step in op.steps:
            if step.state == "running":
                step.state, step.detail = "failed", message

    def _step(self, op: Operation, step_id: str):
        return _StepScope(next(s for s in op.steps if s.id == step_id))

    def _on(self, op: Operation, kube: KubernetesClient) -> None:
        saved = self.state.read(op.cluster_uid)
        if not saved.get("consentedAt"):
            raise _Refused("tracing needs your consent first")
        with self._step(op, "check") as step:
            for namespace, name in MESH_MARKERS:
                if kube.get_object(object_path("apps/v1", "Deployment", name, namespace)):
                    raise _Refused(f"another service mesh runs here ({namespace}/{name}); it was not changed")
            linkerd = kube.get_object(object_path("v1", "Namespace", manifests.LINKERD_NAMESPACE))
            if linkerd and not _ours(linkerd):
                raise _Refused("Linkerd is already installed by someone else; it was not changed")
            for doc in manifests.skeleton():
                found = kube.get_object(doc_path(doc))
                if found and not _ours(found):
                    raise _Refused(f"{doc['kind']} {doc['metadata']['name']} already exists and is not ours; nothing was changed")
            if not kube.get_object(object_path("v1", "Namespace", op.namespace)):
                raise _Refused(f"the application {op.namespace} no longer exists")
            step.detail = "no other mesh"
        with self._step(op, "kinds") as step:
            added = list(saved.get("addedKinds") or [])
            existing = 0
            for doc in manifests.crds():
                found = kube.get_object(doc_path(doc))
                if found and not _ours(found):
                    existing += 1
                    continue
                kube.apply(doc)
                if doc["metadata"]["name"] not in added:
                    added.append(doc["metadata"]["name"])
            self.state.update(op.cluster_uid, addedKinds=added, installed=True)
            step.detail = f"{len(added)} added, {existing} already there"
        with self._step(op, "control-plane") as step:
            plane = manifests.control_plane(certs.generate())
            hooks = [d for d in plane if d["kind"].endswith("WebhookConfiguration")]
            for doc in plane:
                if doc not in hooks:
                    kube.apply(doc)
            # Pods left from an earlier turn hold the previous certificates; restart them onto the new ones.
            stamp = _now_iso()
            for namespace, name in manifests.deployments(plane):
                kube.merge_patch(object_path("apps/v1", "Deployment", name, namespace),
                                 {"spec": {"template": {"metadata": {"annotations": {RESTARTED_AT: stamp}}}}})
            step.detail = f"{len(plane)} objects, new certificates"
        with self._step(op, "ready") as step:
            # Webhooks only once their pods answer: the injector also watches Service creation, and a pod
            # created before it is ready would start without a proxy.
            for namespace, name in manifests.deployments(plane):
                self._wait_rollout(kube, namespace, name)
            for doc in hooks:
                kube.apply(doc)
            collector = manifests.collector(self.otlp_endpoint)
            for doc in collector:
                kube.apply(doc)
            for namespace, name in manifests.deployments(collector):
                # Restarted so its pod is created now, through the injector, even if one ran before.
                kube.merge_patch(object_path("apps/v1", "Deployment", name, namespace),
                                 {"spec": {"template": {"metadata": {"annotations": {RESTARTED_AT: _now_iso()}}}}})
                self._wait_rollout(kube, namespace, name)
                self._wait_meshed(kube, namespace)
            step.detail = "control plane and collector ready"
        with self._step(op, "mesh") as step:
            kube.merge_patch(object_path("v1", "Namespace", op.namespace), {"metadata": {"annotations": {INJECT: "enabled"}}})
            self.state.update(op.cluster_uid, namespace=op.namespace, tracing="on")
            restarted = self._restart_all(kube, op.namespace)
            step.detail = f"{restarted} Deployments restarted with a proxy"
        self.touch()

    def _off(self, op: Operation, kube: KubernetesClient) -> None:
        saved = self.state.read(op.cluster_uid)
        namespace = op.namespace or saved.get("namespace")
        with self._step(op, "unmesh") as step:
            if namespace and kube.get_object(object_path("v1", "Namespace", namespace)):
                kube.merge_patch(object_path("v1", "Namespace", namespace), {"metadata": {"annotations": {INJECT: None}}})
                restarted = self._restart_all(kube, namespace)
                step.detail = f"{restarted} Deployments restarted without a proxy"
            else:
                step.state, step.detail = "skipped", "no application was traced"
        with self._step(op, "park") as step:
            plane = manifests.skeleton()
            for doc in plane:
                if doc["kind"].endswith("WebhookConfiguration"):
                    _delete_ours(kube, doc_path(doc))
            parked = 0
            for namespace_, name in manifests.deployments(plane):
                path = object_path("apps/v1", "Deployment", name, namespace_)
                if _ours(kube.get_object(path) or {}) and kube.merge_patch(path, {"spec": {"replicas": 0}}):
                    parked += 1
            step.detail = f"{parked} parts scaled to zero; webhooks removed"
        self.state.update(op.cluster_uid, tracing="off")

    def _remove(self, op: Operation, kube: KubernetesClient) -> None:
        if not self.state.read(op.cluster_uid).get("installed"):
            raise _Refused("tracing was never installed on this cluster by the engine; nothing was removed")
        self._off(op, kube)
        saved = self.state.read(op.cluster_uid)
        with self._step(op, "delete") as step:
            plane = manifests.skeleton()
            deleted = sum(_delete_ours(kube, doc_path(doc)) for doc in reversed(plane) if doc["kind"] != "Namespace")
            for doc in plane:
                if doc["kind"] == "Namespace":
                    deleted += _delete_ours(kube, doc_path(doc))
            added = set(saved.get("addedKinds") or [])
            for doc in manifests.crds():
                if doc["metadata"]["name"] in added:
                    deleted += _delete_ours(kube, doc_path(doc))
            self.state.update(op.cluster_uid, addedKinds=[], installed=False, namespace=None)
            step.detail = f"{deleted} objects deleted"

    def _wait_meshed(self, kube: KubernetesClient, namespace: str) -> None:
        """A finished rollout can still list the old pod for a moment, so this waits for the proxy briefly."""
        deadline = self._clock() + MESH_CHECK_SECONDS
        while True:
            pods = kube.list_pod_containers(namespace)
            if pods and all("linkerd-proxy" in containers for containers in pods):
                return
            if self._clock() > deadline:
                raise _Refused("the trace collector started without its proxy; turn tracing off and on again")
            self._sleep(POLL_SECONDS)

    def _restart_all(self, kube: KubernetesClient, namespace: str) -> int:
        names = [d.name for d in kube.list_deployments(namespace)]
        stamp = _now_iso()
        for name in names:
            kube.merge_patch(object_path("apps/v1", "Deployment", name, namespace),
                             {"spec": {"template": {"metadata": {"annotations": {RESTARTED_AT: stamp}}}}})
        for name in names:
            self._wait_rollout(kube, namespace, name)
        return len(names)

    def _wait_rollout(self, kube: KubernetesClient, namespace: str, name: str) -> None:
        """Until every replica runs the newest template and is available, like ``kubectl rollout status``."""
        path = object_path("apps/v1", "Deployment", name, namespace)
        deadline = self._clock() + self._ready_timeout
        while True:
            found = kube.get_object(path)
            if found is None:
                raise _Refused(f"{namespace}/{name} disappeared")
            if _rolled_out(found):
                return
            if self._clock() > deadline:
                raise _Refused(f"{namespace}/{name} was not ready within {int(self._ready_timeout)} s")
            self._sleep(POLL_SECONDS)


PLANS = {
    "on": [("check", "Check the cluster"), ("kinds", "Add the kinds tracing needs"),
           ("control-plane", "Start the tracing parts"), ("ready", "Wait until they are ready"),
           ("mesh", "Restart the application with tracing")],
    "off": [("unmesh", "Restart the application without tracing"), ("park", "Stop the tracing parts")],
    "remove": [("unmesh", "Restart the application without tracing"), ("park", "Stop the tracing parts"),
               ("delete", "Delete everything tracing added")],
}


class _Refused(Exception):
    """A step stopped on purpose, with a message for the user."""


class _StepScope:
    def __init__(self, step: Step) -> None:
        self.step = step

    def __enter__(self) -> Step:
        self.step.state = "running"
        return self.step

    def __exit__(self, kind, error, trace) -> bool:
        if kind is None and self.step.state == "running":
            self.step.state = "done"
        return False


def _ours(obj: dict) -> bool:
    labels = (obj.get("metadata") or {}).get("labels") or {}
    return all(labels.get(k) == v for k, v in manifests.MANAGED_BY.items())


def _delete_ours(kube: KubernetesClient, path: str) -> int:
    """Deletes only an object carrying our label: one with the same name that someone installed after us is
    theirs, and Off or Remove must leave it alone."""
    found = kube.get_object(path)
    return int(bool(found) and _ours(found) and bool(kube.delete(path)))


def _rolled_out(deployment: dict) -> bool:
    meta, spec, status = deployment.get("metadata") or {}, deployment.get("spec") or {}, deployment.get("status") or {}
    wanted = spec.get("replicas", 1)
    return (status.get("observedGeneration", 0) >= meta.get("generation", 0)
            and status.get("updatedReplicas", 0) == wanted
            and status.get("replicas", 0) == wanted
            and status.get("availableReplicas", 0) == wanted)

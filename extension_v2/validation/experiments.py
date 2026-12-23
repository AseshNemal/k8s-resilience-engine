"""Experiments: stop a worker, apply a recommendation, stop the worker again.

One open experiment per application. It holds the trials (worker failures the user caused, watched here)
and at most one applied change. The engine never stops a worker. It writes to the cluster only in
``apply`` and ``reset``, both asked for by the user, and only the fields named in the change's targets.

Watching and rollouts run on a worker thread, so a closed page misses nothing. One activity at a time in
the whole backend: a rollout during a trial would look like a failure. After a restart a trial or rollout
is picked up again (the gap is unknown), but an interrupted write is never repeated: it waits for Reset.
"""

import copy
import threading
import time
import uuid
from collections.abc import Callable

from extension_v2.engine.topology.discovery import Topology, resolve
from extension_v2.engine.validation import observation
from extension_v2.engine.validation.changes import API, AUTOSCALER, ChangeRefused, build_targets, digest, read_values, to_patch
from extension_v2.engine.workflow_discovery.compose import for_application
from extension_v2.integrations.kubernetes.client import KubernetesClient, object_path
from extension_v2.integrations.kubernetes.rollout import rolled_out, stalled
from extension_v2.integrations.status import IntegrationError
from extension_v2.validation.store import KEEP_PER_APPLICATION, ExperimentStore, ExperimentStoreError

SAMPLE_SECONDS = 1.0
SAVE_SECONDS = 5.0
"""A quiet trial is saved this often; a change of state at once."""
ROLLOUT_SECONDS = 300.0

APPLIED = ("applied", "kept")
MOVING = ("applying", "rolling", "resetting", "restoring")
"""Writing, waiting for the rollout, writing back, waiting for the restore."""
RESETTABLE = (*APPLIED, "stuck")


class Refused(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def read_topology(kube: KubernetesClient, namespace: str) -> Topology:
    return resolve(namespace, kube.list_services(namespace), kube.list_pods(namespace), kube.list_replicasets(namespace),
                   kube.list_deployments(namespace), kube.list_nodes())


def live_view(topology: Topology) -> dict:
    """What the page draws: workers, and each pod once with the Services it answers for."""
    pods: dict[str, dict] = {}
    for s in topology.services:
        for p in s.pods:
            pods.setdefault(p.name, {"name": p.name, "node": p.node, "ready": p.ready, "services": []})["services"].append(s.service)
    used = {p["node"] for p in pods.values()}
    return {"nodes": [{"name": n.name, "ready": n.ready} for n in topology.nodes if not n.control_plane or n.name in used],
            "services": [s.service for s in topology.services], "pods": list(pods.values())}


class Experiments:
    def __init__(self, open_cluster: Callable[[], KubernetesClient], workflows: Callable[[], list], path: str, *,
                 tracing_busy: Callable[[], bool] = lambda: False, keep_tracing: Callable[[], None] = lambda: None,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 rollout_seconds: float = ROLLOUT_SECONDS) -> None:
        self._open, self._workflows = open_cluster, workflows
        self._store = ExperimentStore(path)
        self._tracing_busy, self._keep_tracing = tracing_busy, keep_tracing
        self._clock, self._sleep, self._rollout_seconds = clock, sleep, rollout_seconds
        self._lock = threading.RLock()
        self._all: list[dict] | None = None
        self._running: list | None = None
        """``[experiment id]`` of the newest activity thread; the list itself is that thread's identity."""
        self._live: dict | None = None

    # ---- what the page asks ----

    def current(self, uid: str, namespace: str) -> dict | None:
        """The open experiment, with its comparisons; picks up an activity a restart interrupted."""
        with self._lock:
            found = self._find(uid, namespace)
            if found is None:
                return None
            self._pick_up(found)
            view = copy.deepcopy(found)
            for trial in view["trials"]:
                trial["comparison"] = observation.compare(trial)
                trial["seconds"] = round((trial["endedAt"] or self._clock()) - trial["startedAt"], 1)
                for key in ("placed", "workflows", "predicted"):
                    del trial[key]
            view["result"] = observation.before_and_after(found["trials"])
            view["busy"] = self._busy(found)
            view["live"] = self._live if self._running and self._running[0] == found["id"] else None
            return view

    def history(self, uid: str, namespace: str) -> list[dict]:
        """Closed experiments, newest first."""
        with self._lock:
            return [{"id": e["id"], "createdAt": e["createdAt"], "closedAt": e["closedAt"], "trials": len(e["trials"]),
                     "change": e["change"] and {"label": e["change"]["label"], "state": e["change"]["state"]},
                     "result": observation.before_and_after(e["trials"])}
                    for e in reversed(self._load()) if e["clusterUid"] == uid and e["namespace"] == namespace and e["closedAt"]]

    def evidence(self, uid: str, namespace: str) -> dict | None:
        """The whole record, for the user to keep: every prediction, sample segment and change."""
        with self._lock:
            found = self._find(uid, namespace)
            if found is None:
                return None
            record = copy.deepcopy(found)
            for trial in record["trials"]:
                trial["comparison"] = observation.compare(trial)
            return {**record, "result": observation.before_and_after(found["trials"])}

    def busy(self) -> bool:
        """A trial or a change is under way: nothing else may restart the application."""
        with self._lock:
            return any(self._busy(e) for e in self._load() if not e["closedAt"])

    # ---- trials ----

    def start_trial(self, uid: str, namespace: str, worker: str) -> None:
        with self._open() as kube:
            self._same_cluster(kube, uid)
            topology = read_topology(kube, namespace)
        workflows = for_application(self._workflows(), uid, namespace)
        with self._lock:
            self._idle()
            experiment = self._find(uid, namespace)
            change = experiment and experiment["change"]
            if change and change["state"] == "stuck":
                raise Refused("CHANGE_STUCK", "the change did not finish; reset it before stopping a worker")
            phase = "after" if change and change["state"] in APPLIED else "before"
            trial = observation.new_trial(uuid.uuid4().hex, phase, worker, topology, workflows, self._clock())
            if worker not in trial["watched"]:
                raise Refused("WORKER_NOT_READY", f"{worker} is not a Ready worker of this application")
            if len(trial["watched"]) < len(trial["predicted"]):
                raise Refused("WORKER_NOT_READY", "a worker is not Ready; bring it back first")
            if not any(trial["baseline"].values()):
                raise Refused("NOTHING_READY", "no Service has a ready replica, so there is nothing to watch")
            if experiment is None or (phase == "before" and change):  # a reset change ends its experiment
                experiment = self._open_new(uid, namespace)
            observation.advance(trial, topology, self._clock())
            experiment["trials"].append(trial)
            self._save()
            self._live = live_view(topology)
            self._begin(experiment, self._watch)

    def stop_trial(self, uid: str, namespace: str) -> None:
        with self._lock:
            trial = self._active_trial(self._find(uid, namespace))
            if trial is None:
                raise Refused("NO_TRIAL", "nothing is being watched")
            trial.update(state="stopped", endedAt=self._clock())
            self._save()

    # ---- the change ----

    def prepare(self, kube: KubernetesClient, uid: str, namespace: str, changes: list[dict], services: list[dict]) -> dict:
        """The exact writes of one recommendation and their digest. Reads only."""
        def get(kind: str, name: str) -> dict | None:
            return kube.get_object(object_path(API[kind], kind, name, namespace))

        scalers = {a.target: a.name for a in kube.list_autoscalers(namespace) or []}
        targets = build_targets(changes, services, get, lambda name: scalers.get(f"Deployment/{name}"))
        return {"targets": targets, "digest": digest(uid, namespace, targets)}

    def apply(self, uid: str, namespace: str, option: dict, prepared: dict, reviewed: str) -> None:
        """``option`` is the recommendation as the server computed it just now; ``reviewed`` the digest the
        user confirmed."""
        if prepared["digest"] != reviewed:
            raise Refused("CHANGE_OUTDATED", "the cluster changed since you reviewed this; review it again")
        with self._open() as kube:
            self._same_cluster(kube, uid)
            topology = read_topology(kube, namespace)
            if any(n["ready"] is not True for n in live_view(topology)["nodes"]):
                raise Refused("WORKER_NOT_READY", "a worker is not Ready; bring it back first")
            for t in prepared["targets"]:
                found = self._read(kube, namespace, t)
                if t["kind"] != AUTOSCALER and not rolled_out(found):
                    raise Refused("ROLLOUT_RUNNING", f"{t['name']} is still rolling out; try again when it has finished")
        before = observation.predict_each_worker(topology, for_application(self._workflows(), uid, namespace))
        with self._lock:
            self._idle()
            experiment = self._find(uid, namespace)
            if experiment and experiment["change"]:
                if experiment["change"]["state"] != "reset":
                    raise Refused("CHANGE_EXISTS", "a change is already applied; reset it or start a new experiment")
                experiment = None
            experiment = experiment or self._open_new(uid, namespace)
            experiment["note"] = None
            experiment["change"] = {
                "id": option["id"], "label": option["label"], "state": "applying", "writing": False, "error": None, "appliedAt": self._clock(),
                "targets": [{**t, "progress": None} for t in prepared["targets"]],
                "digest": reviewed, "predictedBefore": before, "predictedAfter": None,
            }
            self._save()  # what was there before is on disk before the first write
            self._begin(experiment, self._apply)

    def reset(self, uid: str, namespace: str) -> None:
        with self._lock:
            self._idle()
            experiment = self._find(uid, namespace)
            change = experiment and experiment["change"]
            if not change or change["state"] not in RESETTABLE:
                raise Refused("NOTHING_TO_RESET", "no applied change to reset")
            change.update(state="resetting", error=None)
            for t in change["targets"]:
                t["progress"] = None
            self._save()
            self._begin(experiment, self._reset)

    def keep(self, uid: str, namespace: str) -> None:
        with self._lock:
            self._idle()
            experiment = self._find(uid, namespace)
            if not experiment or not experiment["change"] or experiment["change"]["state"] != "applied":
                raise Refused("NOTHING_TO_KEEP", "no applied change to keep")
            experiment["change"]["state"] = "kept"
            self._save()

    def close(self, uid: str, namespace: str) -> None:
        with self._lock:
            experiment = self._find(uid, namespace)
            if experiment is None:
                return
            self._idle()
            if experiment["change"] and experiment["change"]["state"] not in ("kept", "reset"):
                raise Refused("CHANGE_OPEN", "keep or reset the applied change first")
            experiment["closedAt"] = self._clock()
            self._save()

    # ---- the activity thread ----

    def _begin(self, experiment: dict, work: Callable[[dict], None]) -> None:
        mine = self._running = [experiment["id"]]

        def run() -> None:
            try:
                work(experiment)
            except Exception as error:  # noqa: BLE001 - the page must hear about any failure
                with self._lock:
                    self._failed(experiment, getattr(error, "message", None) or str(error) or type(error).__name__)
            finally:
                with self._lock:
                    if self._running is mine:
                        self._running = None

        threading.Thread(target=run, name="validation", daemon=True).start()

    def _failed(self, experiment: dict, message: str) -> None:
        change, trial = experiment["change"], self._active_trial(experiment)
        if trial:
            trial.update(state="stopped", endedAt=self._clock(), unreadable=message)
        elif change and change["state"] == "applying" and not change["writing"]:
            experiment.update(change=None, note=f"Nothing was changed: {message}")  # refused by the dry run
        elif change and change["state"] in MOVING:
            change.update(state="stuck", error=message)
        try:
            self._save()
        except ExperimentStoreError:
            pass  # kept in memory; the next save writes it

    def _watch(self, experiment: dict) -> None:
        trial = self._active_trial(experiment)
        kube, saved, state = None, self._clock(), None
        try:
            while trial is not None and trial["state"] in observation.ACTIVE:
                self._sleep(SAMPLE_SECONDS)
                topology, reason = None, None
                try:
                    kube = kube or self._open()
                    self._same_cluster(kube, experiment["clusterUid"])
                    topology = read_topology(kube, experiment["namespace"])
                except (IntegrationError, Refused) as error:
                    reason = getattr(error, "message", None) or str(error)
                    if kube:
                        kube.close()
                    kube = None
                self._keep_tracing()  # turning tracing off restarts the pods being watched
                with self._lock:
                    if trial["state"] not in observation.ACTIVE:
                        return
                    if topology is None:
                        observation.unreadable(trial, self._clock(), reason)
                    else:
                        observation.advance(trial, topology, self._clock())
                        self._live = live_view(topology)
                    now = self._clock()
                    if trial["state"] != state or now - saved > SAVE_SECONDS:
                        self._save()
                        saved, state = now, trial["state"]
        finally:
            if kube:
                kube.close()

    def _apply(self, experiment: dict) -> None:
        change, namespace = experiment["change"], experiment["namespace"]
        with self._open() as kube:
            self._same_cluster(kube, experiment["clusterUid"])
            for t in change["targets"]:  # every write is checked before the first one is made
                self._write(kube, namespace, t, t["prior"], t["desired"], True)
            with self._lock:
                change["writing"] = True
                self._save()
            for t in change["targets"]:
                stored = self._write(kube, namespace, t, t["prior"], t["desired"], False)
                with self._lock:  # as the API server stored it, defaults included: what Reset must find
                    t["desired"] = read_values(t["kind"], stored, list(t["desired"]))
                    self._save()
            with self._lock:
                change["state"] = "rolling"
                self._save()
            self._roll(experiment, kube)

    def _reset(self, experiment: dict) -> None:
        change, namespace = experiment["change"], experiment["namespace"]
        with self._open() as kube:
            self._same_cluster(kube, experiment["clusterUid"])
            for t in change["targets"]:
                live = read_values(t["kind"], self._read(kube, namespace, t), list(t["prior"]))
                if live != t["prior"]:  # already back, or never written
                    self._write(kube, namespace, t, t["desired"], t["prior"], False)
            with self._lock:
                change["state"] = "restoring"
                self._save()
            self._roll(experiment, kube)

    def _roll(self, experiment: dict, kube: KubernetesClient) -> None:
        """Watch the Deployments until they have finished, then predict again from the placement they got."""
        change, namespace = experiment["change"], experiment["namespace"]
        restoring = change["state"] == "restoring"
        deadline = self._clock() + self._rollout_seconds
        while True:
            objects = [(t, self._read(kube, namespace, t)) for t in change["targets"]]
            topology = read_topology(kube, namespace)
            with self._lock:
                done = all([self._progress(t, obj, restoring) for t, obj in objects])
                self._live = live_view(topology)
            if done:
                break
            reason = next((f"{t['name']}: {why}" for t, obj in objects if (why := stalled(obj))), None)
            if reason or self._clock() > deadline:
                raise Refused("ROLLOUT_STUCK", reason or f"the rollout did not finish within {int(self._rollout_seconds)} s")
            self._sleep(SAMPLE_SECONDS)
        predicted = observation.predict_each_worker(topology, for_application(self._workflows(), experiment["clusterUid"], namespace))
        with self._lock:
            if not restoring:
                change["predictedAfter"] = predicted
            change["state"] = "reset" if restoring else "applied"
            self._save()

    @staticmethod
    def _progress(target: dict, obj: dict, restoring: bool) -> bool:
        if target["kind"] == AUTOSCALER:
            target["progress"] = {"wanted": 1, "updated": 1, "available": 1, "done": True}
            return True
        spec, status = obj.get("spec") or {}, obj.get("status") or {}
        wanted = max(spec.get("replicas", 1), 0 if restoring else target["atLeast"] or 0)
        current = status.get("observedGeneration", 0) >= (obj.get("metadata") or {}).get("generation", 0)
        done = rolled_out(obj) and spec.get("replicas", 1) >= wanted
        # Available replicas include old pods; at least this many of them run the new template.
        updated = status.get("updatedReplicas", 0) if current else 0
        old = status.get("replicas", 0) - updated
        available = max(0, status.get("availableReplicas", 0) - old)
        target["progress"] = {"wanted": wanted, "updated": updated, "available": available, "done": done}
        return done

    @staticmethod
    def _read(kube: KubernetesClient, namespace: str, target: dict) -> dict:
        found = kube.get_object(object_path(API[target["kind"]], target["kind"], target["name"], namespace))
        if found is None:
            raise Refused("OBJECT_GONE", f"{target['kind']} {target['name']} no longer exists")
        return found

    def _write(self, kube: KubernetesClient, namespace: str, target: dict, expected: dict, values: dict, dry_run: bool) -> dict:
        """Only over the values this experiment knows, and only on the version just read: someone else's edit
        is never overwritten."""
        found = self._read(kube, namespace, target)
        if read_values(target["kind"], found, list(expected)) != expected:
            raise Refused("CHANGED_ELSEWHERE", f"{target['name']} was changed by someone else; nothing was written to it")
        patch = to_patch(target["kind"], values)
        patch["metadata"] = {"resourceVersion": found["metadata"].get("resourceVersion")}
        path = object_path(API[target["kind"]], target["kind"], target["name"], namespace)
        stored = kube.merge_patch(path, patch, dry_run=dry_run)
        if stored is None:
            raise Refused("OBJECT_GONE", f"{target['kind']} {target['name']} no longer exists")
        return stored

    # ---- the record ----

    def _load(self) -> list[dict]:
        if self._all is None:
            self._all = self._store.load()
        return self._all

    def _save(self) -> None:
        self._store.save(self._load())

    def _find(self, uid: str, namespace: str) -> dict | None:
        return next((e for e in self._load() if e["clusterUid"] == uid and e["namespace"] == namespace and not e["closedAt"]), None)

    def _open_new(self, uid: str, namespace: str) -> dict:
        previous = self._find(uid, namespace)
        if previous:
            previous["closedAt"] = self._clock()
        experiment = {"id": uuid.uuid4().hex, "clusterUid": uid, "namespace": namespace, "createdAt": self._clock(),
                      "closedAt": None, "trials": [], "change": None, "note": None}
        mine = [e for e in self._load() if e["clusterUid"] == uid and e["namespace"] == namespace]
        for old in mine[:max(0, len(mine) + 1 - KEEP_PER_APPLICATION)]:
            self._all.remove(old)
        self._all.append(experiment)
        return experiment

    @staticmethod
    def _active_trial(experiment: dict | None) -> dict | None:
        return next((t for t in (experiment or {}).get("trials", []) if t["state"] in observation.ACTIVE), None)

    def _busy(self, experiment: dict) -> bool:
        change = experiment["change"]
        return bool(self._active_trial(experiment) or (change and change["state"] in MOVING))

    def _idle(self) -> None:
        if self.busy():
            raise Refused("BUSY", "something is already running; wait for it to finish")
        if self._tracing_busy():
            raise Refused("TRACING_BUSY", "tracing is being switched, which restarts the application; try again when it has finished")

    def _pick_up(self, experiment: dict) -> None:
        if self._running or not self._busy(experiment):
            return
        change, trial = experiment["change"], self._active_trial(experiment)
        if trial:
            # Nobody watched in between: that stretch is unknown.
            last = trial["segments"][-1]["to"] if trial["segments"] else 0
            trial["segments"].append({"from": last, "to": round(self._clock() - trial["startedAt"], 1), "unknown": True})
            self._begin(experiment, self._watch)
        elif change["state"] in ("rolling", "restoring"):
            self._begin(experiment, self._resume_rollout)
        else:
            change.update(state="stuck", error="the backend stopped while it was writing; Reset puts everything back")
            self._save()

    def _resume_rollout(self, experiment: dict) -> None:
        with self._open() as kube:
            self._same_cluster(kube, experiment["clusterUid"])
            self._roll(experiment, kube)

    @staticmethod
    def _same_cluster(kube: KubernetesClient, uid: str) -> None:
        if kube.cluster_uid() != uid:
            raise Refused("CLUSTER_CHANGED", "another cluster is connected; connect the one this experiment belongs to")


__all__ = ["ChangeRefused", "Experiments", "Refused"]

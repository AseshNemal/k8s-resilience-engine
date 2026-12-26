"""Experiments: stop workers, apply a recommendation, stop the same workers again.

One open experiment per application. It holds the trials (worker failures, watched here) and at most one
applied change. The engine writes to the cluster only in ``apply`` and ``reset``, both asked for by the user,
and only the fields named in the change's targets.

A trial the user starts can stop the chosen workers itself (``stops``) and always starts them again: once the
effect is recorded or after the time the user chose, and whenever the user asks. The schedule survives a backend
restart. That a stop was asked for is saved before it is sent, so it is never repeated. Without Docker the user stops them by hand.

Watching and rollouts run on a worker thread, so a closed page misses nothing. One activity at a time in
the whole backend: a rollout during a trial would look like a failure. After a restart a trial or rollout
is picked up again (the gap is unknown), but an interrupted write is never repeated: it waits for Reset.
"""

import copy
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Executor, ThreadPoolExecutor

from app.engine.prediction.service import workers_of
from app.engine.topology.discovery import Topology, resolve
from app.engine.validation import observation, results
from app.engine.validation.change_check import ROUNDS_AFTER, ROUNDS_BEFORE, check_change, suspects
from app.engine.validation.changes import API, AUTOSCALER, ChangeRefused, build_targets, digest, read_values, to_patch
from app.engine.validation.measurement import ANSWER_SECONDS, INTERVAL_SECONDS, MIN_REQUESTS, add_answer, request_key
from app.engine.validation.role_evidence import suggest_roles
from app.engine.workflow_discovery.compose import for_application
from app.integrations.docker.workers import Workers
from app.integrations.kubernetes.client import KubernetesClient, object_path
from app.integrations.kubernetes.rollout import rolled_out, stalled
from app.integrations.status import IntegrationError
from app.validation.requests import Sender, requests_for, send
from app.validation.store import KEEP_PER_APPLICATION, ExperimentStore, ExperimentStoreError

SAMPLE_SECONDS = 1.0
SAVE_SECONDS = 5.0
"""A quiet trial is saved this often; a change of state at once."""
ROLLOUT_SECONDS = 300.0
LEAD_SECONDS = 10.0
"""Normal operation recorded before the workers are stopped."""
RECORD_SECONDS = 10.0
"""How long the full effect is recorded before the workers are started again, when no time was chosen."""
MEASURE_SECONDS = (MIN_REQUESTS + 1) * (ANSWER_SECONDS + INTERVAL_SECONDS)
"""The same when requests are sent: enough of them, even when each one waits for its time limit and one was already
on its way when the failure settled."""
MAX_SENDERS = 32
CHECK_AFTER_SECONDS = 5.0
"""From the end of a rollout to the first request of the Change Check: Kubernetes needs a moment to route to the new pods."""
MAX_DOWN_SECONDS = 240.0
"""Then they are started even if the effect never settled."""
QUIET_SECONDS = 60.0
"""A worker started again before Kubernetes missed it: after this long without a failure the trial ends."""
START_ATTEMPTS = 20

APPLIED = ("applied", "kept")
MOVING = ("applying", "rolling", "checking", "resetting", "restoring")
"""Writing, waiting for the rollout, sending requests, writing back, waiting for the restore."""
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
                 containers: Workers | None = None, tracing_busy: Callable[[], bool] = lambda: False, keep_tracing: Callable[[], None] = lambda: None,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 rollout_seconds: float = ROLLOUT_SECONDS, pool: Callable[[], Executor] = lambda: ThreadPoolExecutor(MAX_SENDERS)) -> None:
        self._open, self._workflows = open_cluster, workflows
        self._store = ExperimentStore(path)
        self._containers = containers or Workers(None)
        self._tracing_busy, self._keep_tracing = tracing_busy, keep_tracing
        self._clock, self._sleep, self._rollout_seconds = clock, sleep, rollout_seconds
        self.pool = pool
        self._lock = threading.RLock()
        self._all: list[dict] | None = None
        self._single: list[dict] = []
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
                for key in ("placed", "workflows", "predicted", "least"):
                    del trial[key]
            latest = {t["phase"]: t["id"] for t in view["trials"]}
            for trial in view["trials"]:
                if trial["id"] != latest[trial["phase"]]:  # the page draws only the latest of each phase
                    trial.update(segments=[], usage=[], answers={})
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

    def results(self, uid: str, namespace: str) -> dict:
        """How often the prediction agreed, over every saved trial of the application."""
        with self._lock:
            return results.summarise(self._of(uid, namespace))

    def results_csv(self, uid: str, namespace: str) -> str:
        with self._lock:
            return results.to_csv(self._of(uid, namespace))

    def role_suggestions(self, uid: str, namespace: str, requests: list[dict]) -> list[dict]:
        """What the measured trials say about the saved roles. ``requests``: as each workflow sends them now."""
        workflows = for_application(self._workflows(), uid, namespace)
        roles = {w.id: {s.service: s.role for s in w.services} for w in workflows}
        names = {w.id: w.name for w in workflows}
        with self._lock:
            trials = [t for e in self._of(uid, namespace) for t in e["trials"]]
            found = suggest_roles(trials, roles, {r["workflow"]: request_key(r) for r in requests if r["paths"]})
        return [{**f, "name": names[f["workflow"]]} for f in found]

    def single_copies(self, uid: str, namespace: str) -> list[str]:
        """The Services the user keeps as one copy: no change adds a second."""
        with self._lock:
            self._load()
            return sorted(s["service"] for s in self._single if s["clusterUid"] == uid and s["namespace"] == namespace)

    def set_single_copies(self, uid: str, namespace: str, services: list[str], single: bool) -> None:
        with self._lock:
            self._load()
            rows = [{"clusterUid": uid, "namespace": namespace, "service": s} for s in sorted(set(services))]
            self._single = [s for s in self._single if s not in rows] + (rows if single else [])
            self._save()

    def broke(self, uid: str, namespace: str, copies: list[str]) -> list[str]:
        """The workflows an earlier change broke that added second copies of the same Services, or some of them."""
        with self._lock:
            changes = [e["change"] for e in self._of(uid, namespace) if e["change"]]
            return sorted({w for c in changes if c.get("copies") and set(c["copies"]) <= set(copies) for w in (c.get("check") or {}).get("broken", ())})

    def _of(self, uid: str, namespace: str) -> list[dict]:
        return [e for e in self._load() if e["clusterUid"] == uid and e["namespace"] == namespace]

    def busy(self) -> bool:
        """A trial or a change is under way: nothing else may restart the application."""
        with self._lock:
            return any(self._busy(e) for e in self._load() if not e["closedAt"])

    # ---- trials ----

    def containers(self, kube: KubernetesClient) -> dict[str, bool]:
        """This cluster's workers the engine can stop and start → running. Empty when it can do neither."""
        try:
            return self._containers.of_cluster(kube.machine_ids())
        except IntegrationError:
            return {}

    def start_workers(self, uid: str) -> None:
        """Start every stopped worker of this cluster."""
        with self._lock:
            self.idle()
        with self._open() as kube:
            self._same_cluster(kube, uid)
            for name, running in self._containers.of_cluster(kube.machine_ids()).items():
                if not running:
                    self._containers.start(name)

    def start_trial(self, uid: str, namespace: str, workers: list[str], stops: bool, hold: float | None = 0,
                    measure: bool = False) -> None:
        """``measure``: send each workflow its request until the trial ends."""
        chosen = sorted(set(workers))
        with self._open() as kube:
            self._same_cluster(kube, uid)
            topology = read_topology(kube, namespace)
            running = self.containers(kube)
            services = kube.list_services(namespace) if measure else []
        workflows = for_application(self._workflows(), uid, namespace)
        requests = [r for r in requests_for(workflows, services) if r["paths"]] if measure else []
        with self._lock:
            self.idle()
            experiment = self._find(uid, namespace)
            change = experiment and experiment["change"]
            if change and change["state"] == "stuck":
                raise Refused("CHANGE_STUCK", "the change did not finish; reset it before stopping workers")
            phase = "after" if change and change["state"] in APPLIED else "before"
            trial = observation.new_trial(uuid.uuid4().hex, phase, chosen, topology, workflows, self._clock())
            if not chosen or not set(chosen) <= set(trial["watched"]):
                raise Refused("WORKER_NOT_READY", "choose Ready workers of this cluster")
            if len(trial["watched"]) < len(workers_of(topology)):
                raise Refused("WORKER_NOT_READY", "a worker is not Ready; start it first")
            if stops and not all(running.get(w) for w in chosen):
                raise Refused("WORKER_NOT_LOCAL", "these workers do not run in this Docker, so they cannot be stopped from here")
            trial.update(stops=stops, hold=hold, requests=requests, measured=sorted(set(running) & set(trial["watched"])))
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
            if self._holds(trial):
                trial["release"] = True  # the watching thread starts them and records the recovery
            else:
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

    def apply(self, uid: str, namespace: str, option: dict, prepared: dict, reviewed: str, check: bool = False) -> None:
        """``option`` is the recommendation as the server computed it just now; ``reviewed`` the digest the
        user confirmed. ``check``: send the workflows' requests before and after it (Change Check)."""
        if prepared["digest"] != reviewed:
            raise Refused("CHANGE_OUTDATED", "the cluster changed since you reviewed this; review it again")
        with self._open() as kube:
            self._same_cluster(kube, uid)
            topology = read_topology(kube, namespace)
            if any(n["ready"] is not True for n in live_view(topology)["nodes"]):
                raise Refused("WORKER_NOT_READY", "a worker is not Ready; start it first")
            for t in prepared["targets"]:
                found = self._read(kube, namespace, t)
                if t["kind"] != AUTOSCALER and not rolled_out(found):
                    raise Refused("ROLLOUT_RUNNING", f"{t['name']} is still rolling out; try again when it has finished")
            services = kube.list_services(namespace) if check else []
        workflows = for_application(self._workflows(), uid, namespace)
        before = observation.predict_each_worker(topology, workflows)
        with self._lock:
            self.idle()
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
                "digest": reviewed, "predictedBefore": before, "predictedAfter": None, "copies": option["copies"],
                "requests": [r for r in requests_for(workflows, services) if r["paths"]] if check else [], "answersBefore": {}, "check": None,
            }
            self._save()  # what was there before is on disk before the first write
            self._begin(experiment, self._apply)

    def reset(self, uid: str, namespace: str) -> None:
        with self._lock:
            self.idle()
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
            self.idle()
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
            self.idle()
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
        counters: dict[str, tuple[float, int]] = {}
        if trial is None:
            return

        def record(workflow_id: str, sent: float, finished: float, status: int | None) -> None:
            with self._lock:
                add_answer(trial, workflow_id, sent, finished, status)

        sender = Sender(self._open, experiment["clusterUid"], self.pool(), self._clock, record) if trial["requests"] else None
        try:
            while trial["state"] in observation.ACTIVE:
                self._sleep(SAMPLE_SECONDS)
                if sender:
                    sender.tick(experiment["namespace"], trial["requests"])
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
                self._measure(trial, counters)
                self._drive(trial)
        finally:
            if kube:
                kube.close()
            for _ in range(START_ATTEMPTS):  # whatever ended the watch, no worker stays stopped
                if not self._holds(trial):
                    break
                self._start_again(trial)
                self._sleep(SAMPLE_SECONDS)
            if sender:
                sender.close()
                with self._lock:
                    self._save()  # with the last answers

    def _measure(self, trial: dict, counters: dict[str, tuple[float, int]]) -> None:
        """CPU is the growth of each worker's counter since the last reading; a restarted worker counts anew."""
        now = self._clock()
        if not trial["measured"] or counters and now - max(at for at, _ in counters.values()) < trial["usageEvery"]:
            return
        try:
            found = {u["name"]: u for u in self._containers.usage() if u["name"] in trial["measured"]}
        except IntegrationError:
            return  # a gap in the chart
        cpu = {n: round((u["cpuNanos"] - counters[n][1]) / (now - counters[n][0]) / 1e6)
               for n, u in found.items() if n in counters and u["cpuNanos"] >= counters[n][1]}
        first = not counters
        counters.clear()
        counters.update({n: (now, u["cpuNanos"]) for n, u in found.items()})
        if found and not first:
            with self._lock:
                observation.add_usage(trial, now, cpu, {n: round(u["memoryBytes"] / 2**20) for n, u in found.items()})

    @staticmethod
    def _holds(trial: dict) -> bool:
        """The engine stopped workers and has not started them again."""
        return trial["stopAt"] is not None and trial["startAt"] is None

    def _drive(self, trial: dict) -> None:
        """Stop the workers once, and start them again when their effect is recorded."""
        now = self._clock()
        if not trial["stops"] or trial["state"] not in observation.ACTIVE:
            return
        if trial["stopAt"] is None:
            if now - trial["startedAt"] < LEAD_SECONDS:
                return
            with self._lock:
                trial["stopAt"] = now
                self._save()  # first: after a crash they are started again, and never stopped twice
            try:
                for worker in trial["workers"]:
                    self._containers.stop(worker)
            except IntegrationError as error:
                with self._lock:
                    trial.update(release=True, workerError=error.message)
        elif self._holds(trial):
            down, hold = now - trial["stopAt"], trial["hold"]
            if hold == 0:
                due = down > MAX_DOWN_SECONDS or trial["settledAt"] is not None and now - trial["settledAt"] >= (MEASURE_SECONDS if trial["requests"] else RECORD_SECONDS)
            else:
                due = hold is not None and down >= hold
            if due or trial["release"]:
                self._start_again(trial)
        elif trial["state"] == "watching" and now - trial["startAt"] > QUIET_SECONDS:
            with self._lock:
                trial.update(state="stopped", endedAt=now)
                self._save()

    def _start_again(self, trial: dict) -> None:
        failure = None
        for worker in trial["workers"]:
            try:
                self._containers.start(worker)
            except IntegrationError as error:
                failure = f"{worker} could not be started: {error.message}"
        with self._lock:
            trial["workerError"] = failure or (trial["workerError"] if trial["release"] else None)
            if failure is None:
                trial["startAt"] = self._clock()
            self._save()

    def _apply(self, experiment: dict) -> None:
        change, namespace = experiment["change"], experiment["namespace"]
        with self._open() as kube:
            self._same_cluster(kube, experiment["clusterUid"])
            for t in change["targets"]:  # every write is checked before the first one is made
                self._write(kube, namespace, t, t["prior"], t["desired"], True)
            change["answersBefore"] = self._ask(kube, namespace, change["requests"], ROUNDS_BEFORE)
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
        workflows = for_application(self._workflows(), experiment["clusterUid"], namespace)
        predicted, check = observation.predict_each_worker(topology, workflows), None
        if change.get("requests") and not restoring:
            with self._lock:
                change["state"] = "checking"
                self._save()
            self._sleep(CHECK_AFTER_SECONDS)
            check = check_change(change["requests"], change["answersBefore"], self._ask(kube, namespace, change["requests"], ROUNDS_AFTER))
            broken = {r["id"] for r in check["workflows"] if r["broken"]}
            check["suspects"] = suspects(change["copies"], [{s.service: s.role for s in w.services} for w in workflows if w.id in broken]) if broken else []
        with self._lock:
            if not restoring:
                change.update(predictedAfter=predicted, check=check)
            change["state"] = "reset" if restoring else "applied"
            self._save()

    def _ask(self, kube: KubernetesClient, namespace: str, requests: list[dict], rounds: int) -> dict[str, list[int | None]]:
        """Workflow id → the status of each round."""
        answers: dict[str, list[int | None]] = {r["workflow"]: [] for r in requests}
        if requests:
            with self.pool() as pool:
                for _ in range(rounds):
                    for r, asked in [(r, pool.submit(send, kube, namespace, r)) for r in requests]:
                        answers[r["workflow"]].append(asked.result())
                    self._sleep(SAMPLE_SECONDS)
        return answers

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
            self._all, self._single = self._store.load()
            for experiment in self._all:
                experiment["trials"] = [observation.upgrade(t) for t in experiment["trials"]]
        return self._all

    def _save(self) -> None:
        self._store.save(self._load(), self._single)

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

    def idle(self) -> None:
        """Refuses while anything is running."""
        if self.busy():
            raise Refused("BUSY", "something is already running; wait for it to finish")
        if self._tracing_busy():
            raise Refused("TRACING_BUSY", "tracing is being switched, which restarts the application; try again when it has finished")

    def resume(self) -> None:
        """Pick up what a restart interrupted, without waiting for a page."""
        with self._lock:
            for experiment in self._load():
                if not experiment["closedAt"]:
                    self._pick_up(experiment)

    def _pick_up(self, experiment: dict) -> None:
        if self._running or not self._busy(experiment):
            return
        change, trial = experiment["change"], self._active_trial(experiment)
        if trial:
            # Nobody watched in between: that stretch is unknown.
            last = trial["segments"][-1]["to"] if trial["segments"] else 0
            trial["segments"].append({"from": last, "to": round(self._clock() - trial["startedAt"], 1), "unknown": True})
            self._begin(experiment, self._watch)
        elif change["state"] in ("rolling", "checking", "restoring"):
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

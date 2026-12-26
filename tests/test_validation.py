"""Stage 6 on a simulated cluster that rolls out, loses workers and enforces the spread rule. These pin the
engine's rules; they are not evidence about a real cluster."""

import copy
import csv
import io
from concurrent.futures import Executor, Future
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.engine.validation import observation
from app.engine.validation.measurement import compare_workflows
from app.engine.workflow_discovery.model import Workflow, WorkflowService
from app.engine.workflow_discovery.store import WorkflowStore
from app.integrations.docker.agent import app as agent_app
from app.integrations.docker.workers import Workers
from app.integrations.kubernetes.client import KubernetesClient
from app.integrations.kubernetes.kubeconfig import Connection
from app.integrations.status import ErrorCode, IntegrationError
from app.main import app
from tests.sim_cluster import SimCluster
from app.validation import experiments as module
from app.validation.experiments import Experiments
from app.validation.requests import Sender

NS = "bookinfo"
W1, W2, W3 = "desktop-worker", "desktop-worker2", "desktop-worker3"


class AtOnce(Executor):
    """Runs each request when it is submitted, so a test needs no real threads."""

    def submit(self, fn, *args):
        future = Future()
        future.set_result(fn(*args))
        return future


class World:
    """Runs activity threads by hand: ``step`` advances the simulated clock one sample at a time."""

    def __init__(self, tmp_path, monkeypatch):
        self.now, self.path = 1000.0, str(tmp_path / "experiments.json")
        self.sim = SimCluster(clock=lambda: self.now)
        self.work, self.script = [], []
        store = WorkflowStore(str(tmp_path / "workflows.json"))
        store.add(lambda _: Workflow("w", "Browse", NS, "uid-sim", (WorkflowService("productpage", "required"), WorkflowService("details", "required"),
                                     WorkflowService("reviews", "optional")), "declared", "now"))
        monkeypatch.setattr(app.state, "workflows", store)
        monkeypatch.setattr(app.state, "settings", Settings(**{**Settings.from_env().__dict__, "allow_settings_writes": True}))
        monkeypatch.setattr(app.state, "open_cluster", self.open, raising=False)
        monkeypatch.setattr(module.threading, "Thread", self.thread)
        self.restart(monkeypatch)
        self.client = TestClient(app, base_url="http://localhost")

    def restart(self, monkeypatch):
        self.work.clear()
        monkeypatch.setattr(app.state, "experiments", Experiments(
            self.open, lambda: app.state.workflows.all(), self.path, containers=self.sim, clock=lambda: self.now, sleep=self.sleep, rollout_seconds=60, pool=AtOnce))

    def open(self):
        return KubernetesClient(Connection(server="https://sim.test", token="t"), 1.0, transport=self.sim.transport())

    def thread(self, target, **_):
        world = self

        class T:
            def start(self):
                world.work.append(target)
        return T()

    def sleep(self, seconds):
        self.now += seconds
        if self.script:
            self.script.pop(0)()
        assert self.now < 20000, "the activity never ended"

    def run(self, *script):
        """Run the waiting activity; each sample first plays one entry of ``script``."""
        self.script = list(script)
        self.work.pop(0)()

    def get(self, path=""):
        return self.client.get(f"/api/validation{path}?namespace={NS}").json()

    def post(self, path, **body):
        return self.client.post(f"/api/validation/{path}", json={"namespace": NS, **body}).json()

    def fail(self, worker, hold=8):
        assert self.post("trial/start", workers=[worker], stop=False)["ok"]
        self.run(lambda: None, lambda: self.sim.stop(worker), *[lambda: None] * hold, lambda: self.sim.start(worker))
        return self.get()["experiment"]["trials"][-1]


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def test_the_whole_experiment(world):
    original = copy.deepcopy({n: d["spec"] for n, d in world.sim.deployments.items()})
    trial = world.fail(W1)
    c = trial["comparison"]
    assert trial["state"] == "recovered" and c["verdict"] == "matched" and c["matched"] == c["compared"] == 4
    assert c["observedDown"] == ["details", "productpage", "ratings"] and c["derivedWorkflows"] == ["Browse"]
    assert {r["service"]: r["observed"] for r in c["services"]}["reviews"] == "degraded"
    assert not world.sim.writes  # watching writes nothing

    best = world.get("/changes")["options"][0]
    assert best["predicted"][W1] == {"down": ["ratings"], "workflows": []}  # no workflow needs ratings, so no change protects it
    assert world.post("apply", change=best["id"], digest=best["digest"])["ok"]
    world.run()
    change = world.get()["experiment"]["change"]
    assert change["state"] == "applied" and all(t["progress"]["done"] for t in change["targets"])
    assert change["predictedBefore"][W1]["failedWorkflows"] == ["Browse"] and change["predictedAfter"][W1]["failedWorkflows"] == []

    after = world.fail(W1)
    assert after["phase"] == "after" and after["comparison"]["verdict"] == "matched" and after["comparison"]["observedDown"] == ["ratings"]
    result = world.get()["experiment"]["result"]
    assert result["comparable"] and result["outcome"] == "improved"

    assert world.post("close")["error"]["code"] == "CHANGE_OPEN"
    assert world.post("keep")["ok"]
    assert world.post("reset")["ok"]  # a kept change can still be put back
    world.run()
    assert world.get()["experiment"]["change"]["state"] == "reset"
    assert {n: d["spec"] for n, d in world.sim.deployments.items()} == original


def test_a_quick_return_is_not_compared(world):
    """The worker is NotReady for one sample, before its pods are marked: that proves nothing either way."""
    assert world.post("trial/start", workers=[W1], stop=False)["ok"]
    real = world.sim.node_ready
    world.run(lambda: setattr(world.sim, "node_ready", lambda n: n != W1), lambda: setattr(world.sim, "node_ready", real))
    c = world.get()["experiment"]["trials"][-1]["comparison"]
    assert c["verdict"] == "not-comparable" and c["observedDown"] is None


def test_an_unreadable_cluster_is_unknown_never_down(world):
    assert world.post("trial/start", workers=[W1], stop=False)["ok"]
    real, broken = world.sim.answer, lambda *_: (500, {"message": "etcd"})
    world.run(lambda: setattr(world.sim, "answer", broken), lambda: None, lambda: setattr(world.sim, "answer", real),
              lambda: world.get() and world.post("trial/stop"))
    trial = world.get()["experiment"]["trials"][-1]
    assert trial["failed"] == [] and trial["comparison"]["verdict"] == "waiting"
    assert any(s.get("unknown") for s in trial["segments"])


def test_a_worker_nobody_chose_is_not_compared(world):
    assert world.post("trial/start", workers=[W1], stop=False)["ok"]
    world.run(lambda: (world.sim.stop(W1), world.sim.stop(W2)), *[lambda: None] * 5, lambda: (world.sim.start(W1), world.sim.start(W2)))
    assert world.get()["experiment"]["trials"][-1]["comparison"]["verdict"] == "not-comparable"


def stopped(world):
    return [n for n, s in world.sim.nodes.items() if s["stopped"] is not None]


@pytest.mark.parametrize("workers", [[W1], [W1, W2], [W1, W2, W3]])
def test_the_engine_stops_any_number_of_workers_and_starts_them_again(world, workers):
    assert world.post("trial/start", workers=workers, stop=True)["ok"]
    seen = []
    world.run(*[lambda: seen.append(stopped(world))] * 40)
    trial = world.get()["experiment"]["trials"][-1]
    assert workers in seen and not stopped(world)
    before, during = trial["usage"][0], next((u for u in trial["usage"] if trial["stopAt"] + 5 < u["at"] + trial["startedAt"] < trial["startAt"]), {"memory": {}})
    assert set(before["cpu"]) == {W1, W2, W3} and not set(workers) & set(during["memory"])  # stopped is no figure, not zero
    assert trial["state"] == "recovered" and trial["comparison"]["verdict"] == "matched"
    assert trial["comparison"]["workers"] == workers


def test_workers_stay_stopped_for_the_chosen_time(world, monkeypatch):
    monkeypatch.setattr(observation, "EXPIRES_SECONDS", 60)  # a hold may outlast it
    assert world.post("trial/start", workers=[W1], stop=True, hold=90)["ok"]
    world.run()
    trial = world.get()["experiment"]["trials"][-1]
    assert trial["state"] == "recovered" and trial["startAt"] - trial["stopAt"] == pytest.approx(90, abs=2)

    assert world.post("trial/start", workers=[W1], stop=True, hold=None)["ok"]
    held = []
    world.run(*[lambda: None] * 100, lambda: held.extend(stopped(world)), lambda: world.post("trial/stop"))
    trial = world.get()["experiment"]["trials"][-1]
    assert held == [W1] and trial["state"] == "recovered" and not stopped(world)


def test_workers_come_back_after_a_restart_and_are_not_stopped_twice(world, monkeypatch):
    assert world.post("trial/start", workers=[W1, W2], stop=True)["ok"]
    saved = []
    world.run(*[lambda: None] * 13, lambda: saved.append(Path(world.path).read_text()))
    world.sim.stop(W1), world.sim.stop(W2)  # as they were when the backend died, just after the stop
    Path(world.path).write_text(saved[0])
    world.restart(monkeypatch)
    stops, real = [], world.sim.stop
    world.sim.stop = lambda n: (stops.append(n), real(n))
    app.state.experiments.resume()  # at startup, with no page open
    world.run()
    assert not stops and not stopped(world)
    assert world.get()["experiment"]["trials"][-1]["state"] == "recovered"


def test_a_failed_stop_or_start_leaves_no_worker_down(world):
    real_stop, real_start, tries = world.sim.stop, world.sim.start, []

    def half(name):
        if name == W2:
            raise IntegrationError(ErrorCode.WORKERS_UNREACHABLE, "Docker is busy")
        real_stop(name)

    def second_time(name):
        tries.append(name)
        if len(tries) < 3:
            raise IntegrationError(ErrorCode.WORKERS_UNREACHABLE, "Docker is busy")
        real_start(name)
    world.sim.stop, world.sim.start = half, second_time
    assert world.post("trial/start", workers=[W1, W2], stop=True)["ok"]
    world.run()
    assert not stopped(world) and not world.get()["experiment"]["busy"]


def test_a_long_trial_keeps_a_small_record_of_the_whole_time():
    trial = {"startedAt": 0, "usage": [], "usageEvery": 5.0}
    for at in range(5000):
        observation.add_usage(trial, at, {}, {})
    assert len(trial["usage"]) <= observation.MAX_USAGE and trial["usage"][0]["at"] == 0 and trial["usage"][-1]["at"] > 4900


def test_only_this_clusters_own_containers_can_be_stopped():
    agent = Workers("unused")
    agent.containers = lambda: [{"name": W1, "running": True, "machineId": "a"}, {"name": W2, "running": True, "machineId": "other"},
                                {"name": W3, "running": True, "machineId": None}]
    assert agent.of_cluster({W1: "a", W2: "b", W3: ""}) == {W1: True}


def test_the_agent_touches_only_worker_containers(monkeypatch):
    calls = []

    def docker(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/containers/json":
            assert "io.x-k8s.kind.role=worker" in request.url.params["filters"]
            return httpx.Response(200, json=[{"Id": "abc", "Names": ["/" + W1], "State": "running"}])
        return httpx.Response(204)
    monkeypatch.setattr(agent_app.state, "transport", httpx.MockTransport(docker), raising=False)
    client = TestClient(agent_app)
    assert client.post("/workers/desktop-control-plane/stop").status_code == 404
    assert not any(method == "POST" for method, _ in calls)
    assert client.post(f"/workers/{W1}/stop").json() == {"ok": True} and calls[-1] == ("POST", "/containers/abc/kill")


def test_apply_refuses_what_was_not_reviewed(world):
    best = world.get("/changes")["options"][0]
    assert world.post("apply", change=best["id"], digest="other")["error"]["code"] == "CHANGE_OUTDATED"
    world.sim.deployments["details-v1"]["spec"]["template"]["spec"]["topologySpreadConstraints"] = [
        {"topologyKey": "rack", "maxSkew": 1, "labelSelector": {"matchLabels": {"app": "details"}}}]
    assert world.post("apply", change=best["id"], digest=best["digest"])["error"]["code"] == "CHANGE_OUTDATED"
    assert not world.sim.writes
    app.state.settings = Settings(**{**app.state.settings.__dict__, "allow_settings_writes": False})
    assert world.post("apply", change=best["id"], digest=best["digest"])["error"]["code"] == "WRITES_DISABLED"


def test_reset_never_overwrites_someone_elses_edit(world):
    best = world.get("/changes")["options"][0]
    world.post("apply", change=best["id"], digest=best["digest"])
    world.run()
    world.sim.deployments["details-v1"]["spec"]["replicas"] = 5
    world.post("reset")
    world.run()
    change = world.get()["experiment"]["change"]
    assert change["state"] == "stuck" and "someone else" in change["error"]
    assert world.sim.deployments["details-v1"]["spec"]["replicas"] == 5


def test_a_stuck_rollout_can_be_reset(world):
    best = world.get("/changes")["options"][0]
    world.sim.blocked = True
    world.post("apply", change=best["id"], digest=best["digest"])
    world.run()
    assert world.get()["experiment"]["change"]["state"] == "stuck"
    assert world.post("trial/start", workers=[W1], stop=False)["error"]["code"] == "CHANGE_STUCK"
    world.sim.blocked = False
    world.post("reset")
    world.run()
    assert world.get()["experiment"]["change"]["state"] == "reset"


def test_a_restart_resumes_watching_and_never_repeats_a_write(world, monkeypatch):
    world.post("trial/start", workers=[W1], stop=False)
    world.now += 30
    world.restart(monkeypatch)
    assert world.get()["experiment"]["trials"][0]["state"] == "watching" and len(world.work) == 1
    world.run(lambda: world.sim.stop(W1), *[lambda: None] * 6, lambda: world.sim.start(W1))
    trial = world.get()["experiment"]["trials"][0]
    assert trial["comparison"]["verdict"] == "matched" and any(s.get("unknown") for s in trial["segments"])

    best = world.get("/changes")["options"][0]
    world.post("apply", change=best["id"], digest=best["digest"])
    world.restart(monkeypatch)  # stopped before the first write
    change = world.get()["experiment"]["change"]
    assert change["state"] == "stuck" and not world.work and not world.sim.writes
    world.post("reset")
    world.run()
    assert world.get()["experiment"]["change"]["state"] == "reset" and not world.sim.writes


def test_different_workers_are_not_a_before_and_after():
    def trial(phase, worker):
        return {"phase": phase, "state": "recovered", "failed": [worker], "workers": [worker], "settledAt": 1, "unplanned": False, "segments": [],
                "requests": [], "answers": {}, "predicted": {"services": {"a": "down"}, "failedWorkflows": [], "assessedWorkflows": 0},
                "baseline": {"a": 1}, "least": {"a": 0}, "workflows": []}
    assert observation.before_and_after([trial("before", "x"), trial("after", "x")])["outcome"] == "same"
    assert not observation.before_and_after([trial("before", "x"), trial("after", "y")])["comparable"]


def measure(world, worker=W1):
    assert world.post("trial/start", workers=[worker], stop=True, measure=True)["ok"]
    world.run()
    return world.get()["experiment"]["trials"][-1]["comparison"]


def set_request(world, path="/productpage", first=()):
    assert world.client.post("/api/workflows/w/entry", json={"service": "productpage", "port": 9080, "path": path, "first": list(first)}).json()["ok"]


def test_a_workflow_is_measured_with_real_requests(world):
    set_request(world)
    assert world.post("requests/try")["statuses"] == {"w": 200}
    comparison = measure(world)
    row = comparison["workflows"][0]
    assert (row["predicted"], row["derived"], row["measured"], row["match"]) == ("fails", "fails", "fails", True)
    assert row["before"]["failed"] == 0 and row["judged"]["sent"] == row["judged"]["failed"] >= 3
    assert measure(world, W2)["workflows"][0]["measured"] == "survives"
    totals = world.get("/results")["results"]
    assert totals["totals"]["workflows"]["agreed"] == 2 and len(totals["cases"]) == 2


def test_a_wrong_role_shows_as_a_false_survives(world):
    """The saved workflow does not know that productpage needs ratings; only a request can tell."""
    set_request(world)
    for name in ("productpage-v1", "details-v1"):
        for pod in world.sim.pods:
            if pod["deployment"] == name:
                pod["node"] = W2
    world.sim.calls["productpage"] = ("details", "ratings")
    comparison = measure(world)
    row = comparison["workflows"][0]
    assert (row["predicted"], row["derived"], row["measured"], row["match"]) == ("survives", "survives", "fails", False)
    assert comparison["verdict"] == "matched"  # every Service did as predicted
    assert world.get("/results")["results"]["totals"]["workflows"]["falseSurvives"] == 1


def test_a_request_that_failed_before_the_stop_is_not_compared(world):
    set_request(world, first=["/missing"])
    row = measure(world)["workflows"][0]
    assert row["measured"] is None and row["match"] is None and "before any worker stopped" in row["reason"]


def test_answers_are_judged_only_while_the_failure_is_settled():
    def judged(answers):
        trial = {"startedAt": 0, "stopAt": 10, "downAt": 50, "settledAt": 52, "startAt": 82, "returnedAt": 95, "requests": [{"workflow": "w"}],
                 "workflows": [{"id": "w", "name": "W"}], "answers": {"w": [[1, 2, 200], [3, 4, 200], [5, 6, 200], *answers]}}
        return compare_workflows(trial, {"w": True}, {"w": True})[0]
    early = [[20, 30, 0], [30, 40, 0]]
    row = judged([*early, [53, 54, 200], [55, 56, 200], [57, 58, 200], [81, 91, 0]])  # the last ended after the restart
    assert row["measured"] == "survives" and row["early"] == {"sent": 2, "failed": 2}
    assert judged([[53, 54, 200], [55, 56, 503], [57, 58, 200]])["measured"] == "intermittent"
    assert judged([[53, 54, None], [55, 56, None], [57, 58, 503]])["measured"] is None  # could not be sent: unknown


def test_results_can_be_exported(world):
    set_request(world)
    world.client.app.state.workflows.replace("w", lambda existing: replace(existing[0], name="=Browse"))
    measure(world)
    rows = list(csv.DictReader(io.StringIO(world.get("/results/csv")["csv"])))
    assert {r["kind"] for r in rows} == {"service", "workflow"} and len(rows) == 5
    assert rows[-1]["name"] == "'=Browse" and rows[-1]["observed"] == "fails"


def test_requests_are_sent_only_inside_docker_desktop(world):
    app.state.settings = Settings(**{**app.state.settings.__dict__, "allow_settings_writes": False})
    assert world.post("requests/try")["error"]["code"] == "WRITES_DISABLED"
    assert world.post("trial/start", workers=[W1], stop=False, measure=True)["error"]["code"] == "WRITES_DISABLED"


def test_a_change_that_breaks_a_workflow_is_worse_even_with_more_services_up(world):
    set_request(world)
    measure(world)
    best = world.get("/changes")["options"][0]
    assert world.post("apply", change=best["id"], digest=best["digest"])["ok"]
    world.run()
    world.sim.calls["productpage"] = ("details", "gone")  # two copies that do not share their data
    measure(world)
    result = world.get()["experiment"]["result"]
    assert len(result["after"]["down"]) < len(result["before"]["down"])
    assert result["broken"] == ["Browse"] and result["outcome"] == "worse"


def test_requests_are_never_sent_to_another_cluster(world):
    sent = []
    sender = Sender(world.open, "another-cluster", AtOnce(), lambda: world.now, lambda *answer: sent.append(answer))
    sender.tick(NS, [{"workflow": "w", "service": "productpage", "port": 9080, "paths": ["/productpage"]}])
    assert sent == []

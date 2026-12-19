import dataclasses

import pytest
from fastapi.testclient import TestClient

from extension_v2.engine.workflow_discovery.store import WorkflowStore
from extension_v2.integrations.kubernetes.client import KubernetesClient
from extension_v2.integrations.kubernetes.kubeconfig import Connection
from extension_v2.main import app
from extension_v2.tests import fakes

CLUSTER = {
    "/apis/apps/v1/deployments": [{"metadata": {"namespace": "shop", "name": "cart-v1"}, "spec": {}, "status": {}}],
    "/api/v1/services": [
        {"metadata": {"namespace": "shop", "name": n}, "spec": {"selector": {"app": n}}} for n in ("cart", "pay")
    ],
}


@pytest.fixture
def api(tmp_path, monkeypatch):
    """The real routes over an in-memory cluster, with writes allowed as inside Docker Desktop."""
    monkeypatch.setattr(app.state, "settings", dataclasses.replace(app.state.settings, allow_settings_writes=True))
    monkeypatch.setattr(app.state, "workflows", WorkflowStore(str(tmp_path / "workflows.json")), raising=False)
    monkeypatch.setattr(app.state, "open_cluster", lambda: KubernetesClient(
        Connection(server="https://cluster.test", token="t"), 1.0, transport=fakes.kubernetes_api(CLUSTER)), raising=False)
    return TestClient(app, base_url="http://localhost")


def declare(api, **change):
    body = {"name": "Checkout", "namespace": "shop",
            "services": [{"service": "cart", "role": "required"}, {"service": "pay", "role": "optional"}]}
    return api.post("/api/workflows", json={**body, **change}).json()


# A declaration is checked against the live cluster: a client could send any service name.
@pytest.mark.parametrize("change, code", [
    ({"namespace": "kube-system"}, "WORKFLOW_UNKNOWN_APPLICATION"),
    ({"services": [{"service": "ghost", "role": "required"}]}, "WORKFLOW_UNKNOWN_SERVICE"),
    ({"services": [{"service": "cart", "role": "optional"}]}, "WORKFLOW_INVALID"),
    ({"services": [{"service": "cart", "role": "critical"}]}, "WORKFLOW_INVALID"),
])
def test_refuses_what_the_cluster_does_not_have(api, change, code):
    assert declare(api, **change)["error"]["code"] == code
    assert api.get("/api/workflows").json()["workflows"] == []


def test_declared_workflow_is_kept_labelled_and_bound_to_its_cluster(api):
    saved = declare(api)["workflow"]
    assert declare(api, name=" checkout ")["error"]["code"] == "WORKFLOW_DUPLICATE"

    listed = api.get("/api/workflows").json()
    assert [w["id"] for w in listed["workflows"]] == [saved["id"]]
    assert (saved["source"], saved["clusterUid"]) == ("declared", "uid-kube-system")

    assert api.post(f"/api/workflows/{saved['id']}/delete").json() == {"ok": True}
    assert api.get("/api/workflows").json()["workflows"] == []


# ---- Sub-workflows ----

import itertools
import random

from extension_v2.engine.workflow_discovery.compose import expand
from extension_v2.engine.workflow_discovery.model import Workflow, WorkflowPart, WorkflowService


def _judge(workflow, by_id, down) -> str:
    """The nesting judged level by level: "fails", "reduced" or "works"."""
    states = [("fails" if s.service in down else "works", s.role) for s in workflow.services]
    states += [(_judge(by_id[p.workflow_id], by_id, down), p.role) for p in workflow.parts]
    if any(state == "fails" and role == "required" for state, role in states):
        return "fails"
    return "reduced" if any(state != "works" for state, _ in states) else "works"


def _flat(workflow, by_id, down) -> str:
    """The same workflow judged as the prediction step does, on its expanded services."""
    expanded = expand(workflow, by_id)
    if any(e.service in down and e.role == "required" for e in expanded):
        return "fails"
    return "reduced" if any(e.service in down for e in expanded) else "works"


# Expansion feeds Failure impact and Recommendations: it must give the same answer as the nesting, for
# every set of services that can be down.
def test_expanding_sub_workflows_gives_the_same_answer_as_judging_them_level_by_level():
    rng = random.Random(7)
    names = ["a", "b", "c", "d", "e"]
    for _ in range(60):
        made: list[Workflow] = []
        for i in range(4):  # each workflow may contain the ones made before it, so there is no loop
            services = tuple(WorkflowService(s, rng.choice(["required", "optional"])) for s in rng.sample(names, rng.randint(0, 3)))
            parts = tuple(WorkflowPart(w.id, rng.choice(["required", "optional"])) for w in rng.sample(made, rng.randint(0, len(made))))
            made.append(Workflow(f"w{i}", f"W{i}", "shop", "uid", services, "declared", "now", parts=parts))
        by_id = {w.id: w for w in made}
        for k in range(len(names) + 1):
            for down in itertools.combinations(names, k):
                for w in made:
                    assert _flat(w, by_id, set(down)) == _judge(w, by_id, set(down))


def test_sub_workflows_are_saved_never_loop_and_are_not_removed_while_in_use(api):
    child = declare(api, name="Pay")["workflow"]
    parent = declare(api, name="Order", services=[], parts=[{"workflow": child["id"], "role": "required"}])["workflow"]
    assert [(e["service"], e["role"], e["via"]) for e in parent["expanded"]] == [
        ("cart", "required", ["Pay"]), ("pay", "optional", ["Pay"])]

    looped = api.post(f"/api/workflows/{child['id']}/update", json={
        "name": "Pay", "namespace": "shop", "services": [{"service": "cart", "role": "required"}],
        "parts": [{"workflow": parent["id"], "role": "required"}]}).json()
    assert looped["error"]["code"] == "WORKFLOW_LOOP"

    assert api.post(f"/api/workflows/{child['id']}/delete").json()["error"]["code"] == "WORKFLOW_IN_USE"
    assert api.post(f"/api/workflows/{parent['id']}/delete").json() == {"ok": True}
    assert api.post(f"/api/workflows/{child['id']}/delete").json() == {"ok": True}


# ---- Testing a workflow ----

import time

import httpx

from extension_v2.integrations.traces.jaeger import JaegerTraceSource
from extension_v2.workflows import testing


def test_a_workflow_test_ticks_only_the_services_its_own_traces_show(api, monkeypatch):
    """Each request carries its own trace ID; a service is ticked only from those traces, never assumed."""
    sent_headers = []
    cluster = {**CLUSTER, "/api/v1/services": [
        {"metadata": {"namespace": "shop", "name": n}, "spec": {"selector": {"app": n}, "ports": [{"port": 80, "protocol": "TCP"}]}}
        for n in ("cart", "pay")]}
    plain = fakes.kubernetes_api(cluster)

    def kube(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/proxy/checkout"):
            sent_headers.append(request.headers["traceparent"])
            return httpx.Response(200)
        return plain.handle_request(request)

    def jaeger(request: httpx.Request) -> httpx.Response:
        trace_id = request.url.path.rsplit("/", 1)[-1]
        # Only the first request's trace has arrived, and it shows cart but not pay.
        if sent_headers and trace_id == sent_headers[0].split("-")[1]:
            return httpx.Response(200, json={"result": {"resourceSpans": fakes.jaeger_trace(trace_id, [("s1", None, "cart", "GET /checkout")])}})
        return httpx.Response(404)

    monkeypatch.setattr(app.state, "open_cluster", lambda: KubernetesClient(
        Connection(server="https://cluster.test", token="t"), 1.0, transport=httpx.MockTransport(kube)), raising=False)
    monkeypatch.setattr(app.state, "open_traces", lambda: JaegerTraceSource("http://jaeger.test", 1.0, transport=httpx.MockTransport(jaeger)), raising=False)
    monkeypatch.setattr(app.state, "workflow_tests", testing.WorkflowTests(), raising=False)
    monkeypatch.setattr(testing, "INTERVAL_SECONDS", 0)

    workflow = declare(api, entry={"service": "cart", "port": 80, "path": "/checkout"})["workflow"]
    assert declare(api, name="Bad entry", entry={"service": "cart", "port": 81, "path": "/"})["error"]["code"] == "WORKFLOW_INVALID"
    assert api.post(f"/api/workflows/{workflow['id']}/test", json={"count": 3}).json()["ok"]
    for _ in range(100):
        result = api.get(f"/api/workflows/{workflow['id']}/test").json()["test"]
        if result["state"] != "running":
            break
        time.sleep(0.02)
    assert (result["state"], result["sent"], result["statuses"], result["traced"]) == ("done", 3, {"200": 3}, 1)
    assert {s["service"]: s["seenIn"] for s in result["services"]} == {"cart": 1, "pay": 0}
    assert len({h.split("-")[1] for h in sent_headers}) == 3  # a fresh trace per request

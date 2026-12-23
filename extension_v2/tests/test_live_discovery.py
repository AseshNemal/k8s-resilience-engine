import dataclasses

import pytest
from fastapi.testclient import TestClient

from extension_v2.engine.workflow_discovery.store import WorkflowStore
from extension_v2.integrations.kubernetes.client import KubernetesClient
from extension_v2.integrations.kubernetes.kubeconfig import Connection
from extension_v2.integrations.traces.jaeger import JaegerTraceSource
from extension_v2.main import app
from extension_v2.tests import fakes
from extension_v2.tests.test_observed_workflows import page
from extension_v2.workflows.live import LiveSessions
from extension_v2.workflows.traffic import TrafficPlan, TrafficRun, TrafficRuns, check_path

CLUSTER = {
    "/apis/apps/v1/deployments": [{"metadata": {"namespace": "bookinfo", "name": "productpage-v1"}, "spec": {}, "status": {}}],
    "/api/v1/services": [{"metadata": {"namespace": "bookinfo", "name": n},
                          "spec": {"selector": {"app": n}, "ports": [{"port": 9080, "protocol": "TCP"}]}}
                         for n in ("productpage", "reviews", "ratings")],
}
KEY = {"namespace": "bookinfo", "entryService": "productpage", "operation": "GET /product/{id}"}


@pytest.fixture
def api(tmp_path, monkeypatch):
    traces = {"productpage.bookinfo": []}  # tests add traces as if they arrived in Jaeger
    monkeypatch.setattr(app.state, "settings", dataclasses.replace(
        app.state.settings, allow_settings_writes=True, workflow_min_requests=3))
    monkeypatch.setattr(app.state, "workflows", WorkflowStore(str(tmp_path / "workflows.json")))
    monkeypatch.setattr(app.state, "live", LiveSessions())
    monkeypatch.setattr(app.state, "traffic", TrafficRuns())
    monkeypatch.setattr(app.state, "open_cluster", lambda: KubernetesClient(
        Connection(server="https://cluster.test", token="t"), 1.0, transport=fakes.kubernetes_api(CLUSTER)), raising=False)
    monkeypatch.setattr(app.state, "open_traces", lambda: JaegerTraceSource(
        "http://jaeger.test", 1.0, transport=fakes.jaeger_api(traces)), raising=False)
    client = TestClient(app, base_url="http://localhost")
    client.traces = traces["productpage.bookinfo"]
    return client


def test_live_namespace_limits_workflows_events_and_targets(api, monkeypatch):
    for path, items in CLUSTER.items():
        other = {**items[0], "metadata": {"namespace": "shop", "name": "cart"}}
        monkeypatch.setitem(CLUSTER, path, [*items, other])
    api.traces.append(page("t1", "1"))
    session = api.post("/api/workflows/live/start?namespace=shop").json()["session"]["id"]
    result = api.get(f"/api/workflows/live/{session}").json()
    assert [a["namespace"] for a in result["applications"]] == ["shop"]
    assert result["events"] == result["workflows"] == []
    assert result["session"]["traces"] == 0
    session = api.post("/api/workflows/live/start?namespace=bookinfo").json()["session"]["id"]
    result = api.get(f"/api/workflows/live/{session}").json()
    assert [event["traceId"] for event in result["events"]] == ["t1"]
    assert [flow["namespace"] for flow in result["workflows"]] == ["bookinfo"]
    assert not api.post("/api/workflows/live/start?namespace=missing").json()["ok"]


def test_each_request_is_shown_once_in_the_group_it_joined(api):
    session = api.post("/api/workflows/live/start").json()["session"]["id"]
    api.traces.extend([page("t1", "1", ratings=False), page("t2", "2")])
    first = api.get(f"/api/workflows/live/{session}").json()
    assert [(e["traceId"], e["workflow"]) for e in first["events"]] == [
        ("t1", "bookinfo/productpage/GET /product/{id}"), ("t2", "bookinfo/productpage/GET /product/{id}")]
    [flow] = first["workflows"]
    assert (flow["requests"], flow["enough"]) == (2, False)
    assert {s["service"]: s["role"] for s in flow["services"]}["ratings"] == "optional"

    api.traces.append(page("t3", "3"))
    second = api.get(f"/api/workflows/live/{session}").json()
    assert [e["traceId"] for e in second["events"]] == ["t3"]  # t1 and t2 are not shown again
    assert (second["workflows"][0]["requests"], second["workflows"][0]["enough"]) == (3, True)

    api.post(f"/api/workflows/live/{session}/stop")
    api.traces.append(page("t4", "4"))
    assert api.get(f"/api/workflows/live/{session}").json()["session"]["traces"] == 3  # a stopped session reads no more


def test_a_reviewed_workflow_keeps_what_the_traces_showed_beside_the_change(api):
    session = api.post("/api/workflows/live/start").json()["session"]["id"]
    api.traces.extend([page("t1", "1", ratings=False), page("t2", "2"), page("t3", "3")])
    api.get(f"/api/workflows/live/{session}")

    base = {**KEY, "session": session}
    assert api.post("/api/workflows/observed", json={**base, "roles": {"details": "required"}}).json()["error"]["code"] \
        == "WORKFLOW_UNKNOWN_SERVICE"  # a service the traces did not show cannot be added
    assert api.post("/api/workflows/observed", json={**base, "roles": dict.fromkeys(
        ("productpage", "reviews", "ratings"), "optional")}).json()["error"]["code"] == "WORKFLOW_INVALID"

    saved = api.post("/api/workflows/observed", json={
        **base, "name": "  View   product ", "roles": {"ratings": "required"}}).json()["workflow"]
    assert saved["name"] == "View product"
    assert {s["service"]: s["role"] for s in saved["services"]}["ratings"] == "required"
    evidence = saved["evidence"]
    assert (evidence["reviewed"], evidence["changedRoles"]) == (True, ["ratings"])
    ratings = next(s for s in evidence["services"] if s["service"] == "ratings")
    assert (ratings["observedRole"], ratings["share"]) == ("optional", pytest.approx(2 / 3))


def test_a_rejected_suggestion_stays_rejected_until_restored(api):
    api.traces.extend([page(f"t{i}", str(i)) for i in range(3)])
    assert api.post("/api/workflows/observed/reject", json=KEY).json()["ok"]
    assert api.get("/api/workflows/observed").json()["workflows"][0]["rejected"] is True
    session = api.post("/api/workflows/live/start").json()["session"]["id"]
    assert api.get(f"/api/workflows/live/{session}").json()["workflows"][0]["rejected"] is True
    assert api.post("/api/workflows/observed/restore", json=KEY).json()["ok"]
    assert api.get("/api/workflows/observed").json()["workflows"][0]["rejected"] is False


@pytest.mark.parametrize("path", ["http://evil.test/", "//evil.test", "/a/../secret", "/a b", "x"])
def test_test_traffic_reaches_only_a_path_on_the_chosen_service(path):
    assert check_path(path) is not None


def test_test_traffic_is_checked_against_the_cluster_and_bounded(api):
    plan = {"namespace": "bookinfo", "service": "productpage", "port": 9080, "path": "/productpage", "count": 3}
    assert api.post("/api/workflows/traffic", json={**plan, "port": 22}).json()["error"]["code"] == "TRAFFIC_INVALID"
    assert api.post("/api/workflows/traffic", json={**plan, "service": "kube-dns"}).json()["error"]["code"] == "TRAFFIC_INVALID"
    assert api.post("/api/workflows/traffic", json={**plan, "count": 501}).json()["error"]["code"] == "TRAFFIC_INVALID"

    run = TrafficRun(TrafficPlan(**plan))
    statuses = iter([200, 200, 503])
    run.run(lambda: next(statuses), sleep=lambda _: None)
    assert (run.state, run.sent, dict(run.statuses)) == ("done", 3, {"200": 2, "503": 1})

    stopped = TrafficRun(TrafficPlan(**plan))
    stopped.stop_requested = True
    stopped.run(lambda: 200, sleep=lambda _: None)
    assert (stopped.state, stopped.sent) == ("stopped", 0)

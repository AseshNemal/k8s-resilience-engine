import dataclasses

import httpx
import pytest
from fastapi.testclient import TestClient

from extension_v2.engine.workflow_discovery.store import WorkflowStore
from extension_v2.integrations.kubernetes.client import KubernetesClient
from extension_v2.integrations.kubernetes.kubeconfig import Connection
from extension_v2.integrations.traces.jaeger import JaegerTraceSource
from extension_v2.main import app
from extension_v2.mapping.steps import ORDER
from extension_v2.tests import fakes
from extension_v2.tests.test_observed_workflows import page


def _pod(name, app_label, node):
    return {"metadata": {"namespace": "bookinfo", "name": name, "labels": {"app": app_label}},
            "spec": {"nodeName": node}, "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}}


CLUSTER = {
    "/apis/apps/v1/deployments": [{"metadata": {"namespace": "bookinfo", "name": "productpage-v1"}, "spec": {}, "status": {}}],
    "/api/v1/services": [{"metadata": {"namespace": "bookinfo", "name": n}, "spec": {"selector": {"app": n}}}
                         for n in ("productpage", "reviews", "ratings")],
    "/api/v1/nodes": [{"metadata": {"name": n}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
                      for n in ("w1", "w2")],
    "/api/v1/namespaces/bookinfo/pods": [_pod("productpage-1", "productpage", "w1"), _pod("reviews-1", "reviews", "w1"),
                                         _pod("reviews-2", "reviews", "w2"), _pod("ratings-1", "ratings", "w2")],
    "/apis/apps/v1/namespaces/bookinfo/replicasets": [],
}


@pytest.fixture
def api(tmp_path, monkeypatch):
    def open_with(jaeger):
        monkeypatch.setattr(app.state, "settings", dataclasses.replace(app.state.settings, workflow_min_requests=3))
        monkeypatch.setattr(app.state, "workflows", WorkflowStore(str(tmp_path / "workflows.json")), raising=False)
        monkeypatch.setattr(app.state, "open_cluster", lambda: KubernetesClient(
            Connection(server="https://cluster.test", token="t"), 1.0, transport=fakes.kubernetes_api(CLUSTER)), raising=False)
        monkeypatch.setattr(app.state, "open_traces", lambda: JaegerTraceSource("http://jaeger.test", 1.0, transport=jaeger),
                            raising=False)
        return TestClient(app, base_url="http://localhost").get("/api/mapping?namespace=bookinfo").json()
    return open_with


STEP_KEYS = {"algorithm", "kind", "status", "input", "output", "explain", "items", "links", "labels"}


# The page draws only these steps, in this order; a step that changes shape must fail here, not on the page.
def test_steps_follow_the_algorithms_in_order_and_keep_one_shape(api):
    body = api(fakes.jaeger_api({"productpage.bookinfo": [page(f"t{i}", str(i)) for i in range(3)]}))
    steps = body["steps"]
    assert [s["algorithm"] for s in steps] == list(ORDER)
    assert all(STEP_KEYS <= s.keys() and s["status"] == "done" for s in steps)
    ids = {i["id"] for s in steps for i in s["items"]}
    assert all(link["from"] in ids and link["to"] in ids for s in steps for link in s["links"])

    grouping, classification, calls, resolution, concentration = (steps[i] for i in range(1, 6))
    assert [i["name"] for i in grouping["items"]] == ["GET /product/{id}"]
    assert {label["value"] for label in classification["labels"]} == {"required (candidate)"}
    assert [(link["from"], link["to"]) for link in calls["links"]] == [
        ("service:productpage", "service:reviews"), ("service:reviews", "service:ratings")]
    assert len([i for i in resolution["items"] if i["kind"] == "pod"]) == 4
    found = {label["target"]: label["value"] for label in concentration["labels"] if label["key"] == "concentration"}
    assert found == {"service:productpage": "single point", "service:reviews": "spread", "service:ratings": "single point"}


# No traces must not hide the deployment: the trace steps say why, the deployment steps still run.
def test_without_traces_the_deployment_is_still_mapped(api):
    steps = api(httpx.MockTransport(lambda request: httpx.Response(503)))["steps"]
    status = {s["algorithm"]: s["status"] for s in steps}
    assert status["Root-Span Grouping"] == "failed"
    assert status["Frequency Classification"] == status["Call-Graph Extraction"] == "blocked"
    assert status["Selector-Based Service Resolution"] == status["Replica Concentration Analysis"] == "done"



# Usage comes from metrics-server; without it, or for a node it has not measured, nothing may read as zero.
def test_usage_is_unknown_not_zero(monkeypatch):
    def read(objects, status=None):
        monkeypatch.setattr(app.state, "open_cluster", lambda: KubernetesClient(
            Connection(server="https://cluster.test", token="t"), 1.0,
            transport=fakes.kubernetes_api({**CLUSTER, **objects}, status=status)), raising=False)
        return TestClient(app, base_url="http://localhost").get(
            "/api/mapping/usage?namespace=bookinfo&cluster=uid-kube-system").json()

    missing = read({}, status={"/apis/metrics.k8s.io/v1beta1/nodes": 503})
    assert not missing["ok"] and missing["error"]["code"] == "METRICS_UNAVAILABLE"

    body = read({
        "/apis/metrics.k8s.io/v1beta1/nodes": [{"metadata": {"name": "w1"}, "usage": {"cpu": "37640824n", "memory": "302Mi"}}],
        "/apis/metrics.k8s.io/v1beta1/namespaces/bookinfo/pods": [
            {"metadata": {"name": "reviews-1"}, "containers": [{"usage": {"cpu": "2m", "memory": "100Mi"}},
                                                               {"usage": {"cpu": "1m", "memory": "5Mi"}}]},
            {"metadata": {"name": "ratings-1"}, "containers": [{"usage": {"memory": "20Mi"}}]}],
    })
    assert set(body["nodes"]) == {"w1"}  # w2 not measured: absent, so unknown on the page
    assert body["nodes"]["w1"]["nano"] == 37640824 and body["nodes"]["w1"]["bytes"] == 302 * 2**20
    assert body["pods"]["reviews-1"] == {"nano": 3_000_000, "bytes": 105 * 2**20, "time": None}
    assert body["pods"]["ratings-1"]["nano"] is None

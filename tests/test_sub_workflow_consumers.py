"""Sub-workflows must not change what Failure impact, Recommendations and the map conclude: a nested workflow
gives the same results as the same workflow written out flat, and a broken nesting never crashes them."""

import dataclasses

import pytest
from fastapi.testclient import TestClient

from extension_v2.engine.workflow_discovery.model import Workflow, WorkflowPart, WorkflowService
from extension_v2.engine.workflow_discovery.store import WorkflowStore
from extension_v2.integrations.kubernetes.client import KubernetesClient
from extension_v2.integrations.kubernetes.kubeconfig import Connection
from extension_v2.main import app
from extension_v2.tests import fakes, test_prediction, test_recommendation


def _w(id, namespace, services=(), parts=(), part_only=False):
    return Workflow(id=id, name=id, namespace=namespace, cluster_uid="uid-kube-system", source="declared",
                    saved_at="2026-12-19T00:00:00Z", services=tuple(WorkflowService(s, r) for s, r in services),
                    parts=tuple(WorkflowPart(p, r) for p, r in parts), part_only=part_only)


def _nested(ns, a, b, c):
    """Browse = a required + c optional; Extra = b required; Order = Browse required + Extra optional."""
    return [_w("Browse", ns, [(a, "required"), (c, "optional")]), _w("Extra", ns, [(b, "required")]),
            _w("Order", ns, parts=[("Browse", "required"), ("Extra", "optional")])]


def _flat(ns, a, b, c):
    """The same three workflows, Order written out by hand."""
    return [_w("Browse", ns, [(a, "required"), (c, "optional")]), _w("Extra", ns, [(b, "required")]),
            _w("Order", ns, [(a, "required"), (c, "optional"), (b, "optional")])]


@pytest.fixture
def run(tmp_path, monkeypatch):
    def call(workflows, cluster, path):
        store = WorkflowStore(str(tmp_path / f"w{len(list(tmp_path.iterdir()))}.json"))
        for w in workflows:
            store.add(lambda existing, w=w: w)
        monkeypatch.setattr(app.state, "workflows", store, raising=False)
        monkeypatch.setattr(app.state, "open_cluster", lambda: KubernetesClient(
            Connection(server="https://cluster.test", token="t"), 1.0, transport=fakes.kubernetes_api(cluster)), raising=False)
        body = TestClient(app, base_url="http://localhost").get(path).json()
        assert body["ok"], body
        return body
    return call


def test_failure_impact_is_the_same_for_a_nested_workflow_and_its_flat_form(run):
    args = ("bookinfo", "productpage", "reviews", "ratings")
    nested = run(_nested(*args), test_prediction.CLUSTER, "/api/prediction?namespace=bookinfo")
    flat = run(_flat(*args), test_prediction.CLUSTER, "/api/prediction?namespace=bookinfo")
    assert nested["scenarios"] == flat["scenarios"]
    assert [w["name"] for w in nested["workflows"]] == ["Browse", "Extra", "Order"]


def test_recommendations_are_the_same_for_a_nested_workflow_and_its_flat_form(run):
    args = ("shop", "a", "b", "c")
    nested = run(_nested(*args), test_recommendation.CLUSTER, "/api/recommendation?namespace=shop")["run"]
    flat = run(_flat(*args), test_recommendation.CLUSTER, "/api/recommendation?namespace=shop")["run"]
    assert nested["cands"][0]["score"] == flat["cands"][0]["score"]
    assert [c["label"] for c in nested["cands"]] == [c["label"] for c in flat["cands"]]


def test_a_part_only_workflow_counts_once_through_the_workflow_that_contains_it(run):
    """Browse and Extra as steps of Order: a failure breaks one user action, not three."""
    args = ("bookinfo", "productpage", "reviews", "ratings")
    parts = [dataclasses.replace(w, part_only=w.id != "Order") for w in _nested(*args)]
    counted = run(parts, test_prediction.CLUSTER, "/api/prediction?namespace=bookinfo")
    alone = run([_flat(*args)[2]], test_prediction.CLUSTER, "/api/prediction?namespace=bookinfo")
    assert [w["name"] for w in counted["workflows"]] == ["Order"]
    assert counted["scenarios"] == alone["scenarios"]
    assert max(sc["blastRadius"] for sc in counted["scenarios"]) == max(sc["blastRadius"] for sc in alone["scenarios"])
    listed = run(parts, test_prediction.CLUSTER, "/api/workflows")
    assert {w["name"]: w["counted"] for w in listed["workflows"]} == {"Browse": False, "Extra": False, "Order": True}


def test_a_broken_nesting_is_left_out_never_crashes_the_scans(run):
    broken = [_w("Lost", "bookinfo", parts=[("gone", "required")]), _w("Fine", "bookinfo", [("ratings", "required")])]
    body = run(broken, test_prediction.CLUSTER, "/api/prediction?namespace=bookinfo")
    assert [w["name"] for w in body["workflows"]] == ["Fine"]
    listed = run(broken, test_prediction.CLUSTER, "/api/workflows")
    assert [w["problem"] is not None for w in listed["workflows"]] == [True, False]


def test_the_map_draws_a_nested_workflow_with_every_service_it_needs(tmp_path, monkeypatch):
    import httpx

    from extension_v2.integrations.traces.jaeger import JaegerTraceSource
    from extension_v2.tests import test_mapping

    store = WorkflowStore(str(tmp_path / "workflows.json"))
    for w in _nested("bookinfo", "productpage", "reviews", "ratings"):
        store.add(lambda existing, w=w: w)
    monkeypatch.setattr(app.state, "workflows", store, raising=False)
    monkeypatch.setattr(app.state, "open_cluster", lambda: KubernetesClient(
        Connection(server="https://cluster.test", token="t"), 1.0, transport=fakes.kubernetes_api(test_mapping.CLUSTER)), raising=False)
    monkeypatch.setattr(app.state, "open_traces", lambda: JaegerTraceSource(
        "http://jaeger.test", 1.0, transport=httpx.MockTransport(lambda r: httpx.Response(503))), raising=False)
    body = TestClient(app, base_url="http://localhost").get("/api/mapping?namespace=bookinfo").json()
    saved = next(s for s in body["steps"] if s["algorithm"] == "Saved workflows")
    order = {link["to"] for link in saved["links"] if link["from"] == "workflow:saved:Order"}
    assert order == {"service:productpage", "service:reviews", "service:ratings"}

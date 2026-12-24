import dataclasses

import pytest
from fastapi.testclient import TestClient

from extension_v2.engine.prediction.scenarios import plan
from extension_v2.engine.workflow_discovery.model import Workflow, WorkflowService
from extension_v2.engine.workflow_discovery.store import WorkflowStore
from extension_v2.integrations.kubernetes.client import KubernetesClient
from extension_v2.integrations.kubernetes.kubeconfig import Connection
from extension_v2.main import app
from extension_v2.tests import fakes


def _pod(name, app_label, node, ready=True):
    return {"metadata": {"namespace": "bookinfo", "name": name, "labels": {"app": app_label}},
            "spec": {"nodeName": node},
            "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": str(ready)}]}}


CLUSTER = {
    "/apis/apps/v1/deployments": [{"metadata": {"namespace": "bookinfo", "name": "productpage-v1"}, "spec": {}, "status": {}}],
    "/api/v1/services": [{"metadata": {"namespace": "bookinfo", "name": n}, "spec": {"selector": {"app": n}}}
                         for n in ("productpage", "reviews", "ratings", "details")],
    "/api/v1/nodes": [{"metadata": {"name": n}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
                      for n in ("w1", "w2")],
    "/api/v1/namespaces/bookinfo/pods": [_pod("productpage-1", "productpage", "w1"), _pod("reviews-1", "reviews", "w1"),
                                         _pod("reviews-2", "reviews", "w2"), _pod("ratings-1", "ratings", "w2"),
                                         _pod("details-1", "details", "w2", ready=False)],
    "/apis/apps/v1/namespaces/bookinfo/replicasets": [],
}


def _workflow(name, required, optional=()):
    return Workflow(id=name, name=name, namespace="bookinfo", cluster_uid="uid-kube-system", source="declared",
                    saved_at="2026-12-16T00:00:00Z",
                    services=tuple(WorkflowService(s, "required") for s in required)
                    + tuple(WorkflowService(s, "optional") for s in optional))


@pytest.fixture
def predict(tmp_path, monkeypatch):
    def run(*workflows):
        store = WorkflowStore(str(tmp_path / "workflows.json"))
        for w in workflows:
            store.add(lambda existing, w=w: w)
        monkeypatch.setattr(app.state, "workflows", store, raising=False)
        monkeypatch.setattr(app.state, "open_cluster", lambda: KubernetesClient(
            Connection(server="https://cluster.test", token="t"), 1.0, transport=fakes.kubernetes_api(CLUSTER)), raising=False)
        body = TestClient(app, base_url="http://localhost").get("/api/prediction?namespace=bookinfo").json()
        assert body["ok"], body
        return body
    return run


def _named(body, scenario):
    names = lambda key, idx: [body[key][i]["name"] for i in idx]  # noqa: E731
    return {"failed": names("workers", scenario["failed"]), "down": names("services", scenario["down"]),
            "degraded": names("services", scenario["degraded"]),
            "failedWorkflows": [body["workflows"][f["workflow"]]["name"] for f in scenario["failedWorkflows"]],
            "blastRadius": scenario["blastRadius"]}


# Member 3's rules over sets of nodes: down only when no ready replica is left; a workflow fails only through a
# required service; one already broken today is never blamed on a node and stays out of the blast radius.
def test_every_failure_set_follows_the_survival_rules(predict):
    body = predict(_workflow("Product", ["productpage", "reviews"], optional=["ratings"]),
                   _workflow("Ratings", ["ratings"]), _workflow("Details", ["details"]))
    assert [(w["name"], w["assessed"], w["brokenToday"]) for w in body["workflows"]] == [
        ("Product", True, []), ("Ratings", True, []), ("Details", False, ["details"])]
    assert body["plan"] == {"workers": 2, "maxFailed": 2, "scenarios": 3, "complete": True, "budget": 5000}

    w1, w2, both = (_named(body, s) for s in body["scenarios"])
    assert w1 == {"failed": ["w1"], "down": ["productpage"], "degraded": ["reviews"],
                  "failedWorkflows": ["Product"], "blastRadius": pytest.approx(50.0)}
    assert w2 == {"failed": ["w2"], "down": ["ratings"], "degraded": ["reviews"],
                  "failedWorkflows": ["Ratings"], "blastRadius": pytest.approx(50.0)}
    assert body["scenarios"][1]["reducedWorkflows"] == [{"workflow": 0, "lost": [2]}]  # Product survives without ratings
    assert both["down"] == ["productpage", "ratings", "reviews"] and both["blastRadius"] == pytest.approx(100.0)
    assert "details" not in both["down"]  # down before any failure: not caused by it


# Without a workflow the impact on users is unknown, never 0%.
def test_without_workflows_the_blast_radius_is_unknown(predict):
    body = predict()
    assert body["workflows"] == [] and all(s["blastRadius"] is None for s in body["scenarios"])
    assert _named(body, body["scenarios"][0])["down"] == ["productpage"]


# A size is checked completely or not at all; single failures always are.
@pytest.mark.parametrize("workers, budget, expected", [(3, 5000, (3, 7)), (10, 60, (2, 55)), (10, 5, (1, 10)), (0, 10, (0, 0))])
def test_plan_fits_whole_sizes_in_the_budget(workers, budget, expected):
    p = plan(workers, budget)
    assert (p.max_failed, p.total) == expected

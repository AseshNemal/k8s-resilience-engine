"""Stage 5 through its route, on an in-memory cluster: no kubeconfig, no network."""

import time

from fastapi.testclient import TestClient

from extension_v2.engine.workflow_discovery.store import WorkflowStore
from extension_v2.integrations.kubernetes.client import KubernetesClient
from extension_v2.integrations.kubernetes.kubeconfig import Connection
from extension_v2.main import app
from extension_v2.tests import fakes

WORKERS = ("w1", "w2", "w3")
APPS = ("a", "b", "c")


def _pod(app_label, node):
    return {"metadata": {"namespace": "shop", "name": f"{app_label}-1", "labels": {"app": app_label},
                         "ownerReferences": [{"kind": "ReplicaSet", "name": f"{app_label}-rs", "uid": f"rs-{app_label}", "controller": True}]},
            "spec": {"nodeName": node, "containers": [{"name": app_label, "resources": {"requests": {"cpu": "500m", "memory": "1500Mi"}}}]},
            "status": {"phase": "Running", "qosClass": "Burstable", "conditions": [{"type": "Ready", "status": "True"}]}}


# One single-replica service per 2 GiB worker, each needing 1500Mi: a lost pod finds no room on a survivor.
CLUSTER = {
    "/apis/apps/v1/deployments": [{"metadata": {"namespace": "shop", "name": a, "uid": f"d-{a}"}, "spec": {}, "status": {}} for a in APPS],
    "/api/v1/services": [{"metadata": {"namespace": "shop", "name": a}, "spec": {"selector": {"app": a}}} for a in APPS],
    "/api/v1/nodes": [{"metadata": {"name": w}, "status": {
        "conditions": [{"type": "Ready", "status": "True"}],
        "allocatable": {"cpu": "2", "memory": "2Gi", "pods": "110"}, "capacity": {"cpu": "2", "memory": "2Gi", "pods": "110"}}}
        for w in WORKERS],
    "/api/v1/pods": [_pod(a, w) for a, w in zip(APPS, WORKERS)],
    "/api/v1/namespaces/shop/pods": [_pod(a, w) for a, w in zip(APPS, WORKERS)],
    "/apis/apps/v1/namespaces/shop/replicasets": [
        {"metadata": {"namespace": "shop", "name": f"{a}-rs", "uid": f"rs-{a}", "ownerReferences": [{"kind": "Deployment", "name": a, "uid": f"d-{a}", "controller": True}]}} for a in APPS],
    "/apis/metrics.k8s.io/v1beta1/nodes": [{"metadata": {"name": w}, "usage": {"cpu": "300m", "memory": "1400Mi"}} for w in WORKERS],
    "/apis/metrics.k8s.io/v1beta1/namespaces/shop/pods": [
        {"metadata": {"namespace": "shop", "name": f"{a}-1"}, "containers": [{"name": a, "usage": {"cpu": "200m", "memory": "1200Mi"}}]} for a in APPS],
}


def test_a_failure_with_no_room_left_asks_for_a_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(app.state, "workflows", WorkflowStore(str(tmp_path / "workflows.json")), raising=False)
    monkeypatch.setattr(app.state, "open_cluster", lambda: KubernetesClient(
        Connection(server="https://cluster.test", token="t"), 1.0, transport=fakes.kubernetes_api(CLUSTER)), raising=False)
    body = TestClient(app, base_url="http://localhost").get("/api/recommendation?namespace=shop").json()
    assert body["ok"], body
    run = body["run"]
    today = run["cands"][0]["score"]
    assert (today["sNow"], today["sAfter"], today["sOf"]) == (6, 6, 9)  # one of three Services lost, and it stays lost
    lead = run["cands"][run["rankedCluster"][0]]
    assert lead["kind"] == "ADD_WORKER"
    assert lead["score"]["sAfter"] == 9  # the lost pod is rescheduled onto the added worker
    assert body["notRead"] == ["autoscalers", "budgets", "quotas", "claims"]  # 404 here: read as not served, never as none


def test_a_scan_reports_its_steps_then_the_same_result(tmp_path, monkeypatch):
    monkeypatch.setattr(app.state, "workflows", WorkflowStore(str(tmp_path / "workflows.json")), raising=False)
    monkeypatch.setattr(app.state, "open_cluster", lambda: KubernetesClient(
        Connection(server="https://cluster.test", token="t"), 1.0, transport=fakes.kubernetes_api(CLUSTER)), raising=False)
    client = TestClient(app, base_url="http://localhost")
    scan = client.post("/api/recommendation/scan?namespace=shop").json()
    for _ in range(200):
        body = client.get(f"/api/recommendation/scan/{scan['id']}").json()
        if body["state"] == "done":
            break
        time.sleep(0.02)
    assert body["state"] == "done" and body["result"]["ok"]
    names = [s["name"] for s in body["steps"]]
    assert names[0] == "Connecting to the cluster" and names[-1] == "Ranking"
    assert all(s["state"] == "done" for s in body["steps"])
    assert body["result"]["run"]["cands"][0]["score"] == client.get("/api/recommendation?namespace=shop").json()["run"]["cands"][0]["score"]

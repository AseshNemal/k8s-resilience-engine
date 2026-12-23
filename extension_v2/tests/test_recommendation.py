"""Stage 5 through its route, on an in-memory cluster: no kubeconfig, no network."""

import time

from fastapi.testclient import TestClient

from extension_v2.engine.recommendation.model import Flow, Model, Pod, Service, Worker, Workload
from extension_v2.engine.recommendation.service import recommend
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


# No second replica fits on any worker.
CLUSTER = {
    "/apis/apps/v1/deployments": [{"metadata": {"namespace": "shop", "name": a, "uid": f"d-{a}"}, "spec": {}, "status": {}} for a in APPS],
    "/api/v1/services": [{"metadata": {"namespace": "shop", "name": a}, "spec": {"selector": {"app": a}}} for a in APPS],
    "/api/v1/nodes": [{"metadata": {"name": w, "labels": {"kubernetes.io/hostname": w}}, "status": {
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


def test_capacity_alone_cannot_save_a_lost_replica(tmp_path, monkeypatch):
    monkeypatch.setattr(app.state, "workflows", WorkflowStore(str(tmp_path / "workflows.json")), raising=False)
    monkeypatch.setattr(app.state, "open_cluster", lambda: KubernetesClient(
        Connection(server="https://cluster.test", token="t"), 1.0, transport=fakes.kubernetes_api(CLUSTER)), raising=False)
    body = TestClient(app, base_url="http://localhost").get("/api/recommendation?namespace=shop").json()
    assert body["ok"], body
    run = body["run"]
    today = run["cands"][0]["score"]
    assert today == {"sNow": 6, "sOf": 9, "aNow": 9, "aOf": 18}
    assert len(run["sets"]) == 6 and [0, 1, 2] not in run["sets"]
    assert not run["ranked"] and not run["rankedCluster"]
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


def _placement(locations):
    workers = [Worker(name, True, zone, {"kubernetes.io/hostname": name}, [], [],
                      {"alloc": 2000, "req": 500}, {"alloc": 4096, "req": 1024},
                      {"max": 10, "used": 1}, None)
               for name, zone in zip(WORKERS, ("east", "east", "west"))]
    services = [Service(name, [Workload(name, name, "Deployment", 100, 128, "Burstable", None,
                                        "none", False, False, {}, [], {"app": name})])
                for name in APPS[:len(locations)]]
    pods = [Pod(f"{si}-{i}", si, 0, w) for si, nodes in enumerate(locations) for i, w in enumerate(nodes)]
    return Model("shop", workers, services, pods, [], False)


def test_zone_move_without_a_survival_gain_is_unranked():
    model = _placement([[0, 1]])
    run = recommend(model, budget=20)
    move = run["cands"][1]
    assert move["r"]["steps"] == [{"svc": 0, "from": 1, "to": 2}]
    rule = move["changes"][0]["topologySpreadConstraints"][0]
    assert rule["topologyKey"] == "topology.kubernetes.io/zone"
    assert move["score"] == run["cands"][0]["score"]
    assert not run["ranked"]
    model.workers[2].taints = ["reserved=true:NoSchedule"]
    assert not recommend(model, budget=20)["feasible"]


def test_every_crowded_replica_needs_a_distinct_confirmed_target():
    model = _placement([[0, 0, 0]])
    run = recommend(model, budget=20)
    lead = run["cands"][run["ranked"][0]]
    assert {p["w"] for p in lead["r"]["pods"] if not p["moved"]} == {0, 1, 2}
    rule = lead["changes"][0]["topologySpreadConstraints"][0]
    assert rule["minDomains"] == 3 and rule["whenUnsatisfiable"] == "DoNotSchedule"
    assert rule["topologyKey"] == "kubernetes.io/hostname"
    model.workers[2].pods = None
    assert not recommend(model, budget=20)["ranked"]


def test_criticality_decides_which_replica_gets_the_last_quota_slot():
    model = _placement([[0], [1]])
    model.quota = {"pods": 1, "cpu": None, "mem": None}
    model.workflows = [Flow("browse", "declared", "Low", 1, [0], []),
                       Flow("buy", "declared", "High", 3, [1], [])]
    run = recommend(model, budget=20)
    assert [run["cands"][i]["label"] for i in run["ranked"]] == ["b", "a"]
    assert run["cands"][run["ranked"][0]]["score"]["sNow"] == 11
    assert not run["rankedCluster"]


def test_cluster_ladder_requires_a_gain_over_the_leading_change():
    model = _placement([[0]])
    for worker in model.workers:
        worker.use = {"cpu": 100, "mem": 200}
        worker.other = {"cpu": 0, "mem": 0, "useCpu": 0, "useMem": 0}
    run = recommend(model, budget=20)
    lead = run["cands"][run["ranked"][0]]
    pairs = [run["cands"][i] for i in run["rankedCluster"]]
    assert [c["kind"] for c in pairs] == ["ADD_WORKER"]
    assert pairs[0]["changes"] == lead["changes"]
    assert pairs[0]["score"]["sNow"] == lead["score"]["sNow"]
    assert pairs[0]["score"]["aNow"] > lead["score"]["aNow"]

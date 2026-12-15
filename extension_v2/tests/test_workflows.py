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

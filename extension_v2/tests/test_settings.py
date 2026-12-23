from fastapi.testclient import TestClient

from extension_v2.main import app


# On a TCP port the API must not be reachable through another host name (DNS rebinding), and nothing
# that changes state may answer: a web page could otherwise plant a credential or restart the backend.
def test_tcp_mode_refuses_rebinding_and_writes():
    assert not app.state.settings.allow_settings_writes
    assert TestClient(app, base_url="http://attacker.example").get("/api/health").status_code == 400

    local = TestClient(app, base_url="http://localhost")
    for path, body in [("/api/connect/credential", {"kubeconfig": "x"}), ("/api/settings/forget-cluster", None),
                       ("/api/settings/restart", None), ("/api/workflows", {"name": "x", "namespace": "x", "services": []}),
                       ("/api/workflows/x/delete", None)]:
        assert local.post(path, json=body).json()["error"]["code"] == "WRITES_DISABLED"

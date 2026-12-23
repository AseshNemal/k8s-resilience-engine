import dataclasses

import pytest
from fastapi.testclient import TestClient

from extension_v2.engine.workflow_discovery.auto_discovery import group_by_entry
from extension_v2.engine.workflow_discovery.dependency_classifier import classify
from extension_v2.engine.workflow_discovery.service import discover_workflows
from extension_v2.engine.workflow_discovery.store import WorkflowStore
from extension_v2.integrations.kubernetes.client import KubernetesClient
from extension_v2.integrations.kubernetes.kubeconfig import Connection
from extension_v2.integrations.kubernetes.models import Service
from extension_v2.integrations.traces.jaeger import JaegerTraceSource
from extension_v2.integrations.traces.normalize import traces_from_otlp
from extension_v2.main import app
from extension_v2.tests import fakes

GET = {"http.method": "GET"}


def page(trace_id: str, product: str, *, ratings: bool = True, ratings_error: bool = False, failed: bool = False):
    """Bookinfo through Istio's gateway: gateway → productpage → reviews (→ ratings on some requests)."""
    spans = [
        ("g", None, "istio-ingressgateway.istio-system", "ingress", {**GET, "http.url": f"http://x/product/{product}"}),
        ("p", "g", "productpage.bookinfo", "page", {**GET, "http.url": f"http://productpage:9080/product/{product}",
                                                     **({"http.status_code": "500"} if failed else {})}),
        ("r", "p", "reviews.bookinfo", "reviews", GET),
    ]
    if ratings:
        spans.append(("t", "r", "ratings.bookinfo", "ratings", {**GET, "error": ratings_error}))
    return fakes.jaeger_trace(trace_id, spans)


def traces(*raw):
    return [t for r in raw for t in traces_from_otlp({"resourceSpans": r})]




def test_requests_are_grouped_under_the_application_service_the_gateway_called():
    batch = traces(page("t1", "1"), page("t2", "2f0c9a1b7e3d4c55"),
                   fakes.jaeger_trace("t3", [("h", None, "productpage.bookinfo", "health", {**GET, "http.url": "/healthz"})]))
    [group] = group_by_entry(batch, lambda name: name != "istio-ingressgateway.istio-system")
    assert (group.entry_service, group.operation, len(group.requests)) == ("productpage.bookinfo", "GET /product/{id}", 2)
    assert {s.service for s in group.requests[0].spans} == {"productpage.bookinfo", "reviews.bookinfo", "ratings.bookinfo"}


def test_roles_follow_the_share_of_requests_and_errors_are_counted_apart():
    batch = traces(page("t1", "1", ratings_error=True, failed=True), page("t2", "1", ratings_error=True),
                   page("t3", "1", ratings=False), page("t4", "1"))
    [group] = group_by_entry(batch, lambda name: "bookinfo" in name and "istio" not in name)
    evidence = {e.service: e for e in classify(group.requests, required_share=1.0)}
    assert evidence["reviews.bookinfo"].role == "required"
    ratings = evidence["ratings.bookinfo"]
    assert (ratings.role, ratings.share, ratings.errors, ratings.failed_with) == ("optional", pytest.approx(0.75), 2, 1)


def test_a_bare_trace_name_found_in_two_applications_is_not_linked():
    batch = traces(fakes.jaeger_trace("t1", [("a", None, "cart", "checkout", {**GET, "http.route": "/checkout"})]))
    applications = {ns: [Service(ns, "cart")] for ns in ("shop", "shop-staging")}
    discovery = discover_workflows(batch, applications, required_share=1.0, min_requests=1)
    assert discovery.workflows == ()
    assert discovery.unlinked[0].namespaces == ("shop", "shop-staging")


CLUSTER = {
    "/apis/apps/v1/deployments": [{"metadata": {"namespace": "bookinfo", "name": "productpage-v1"}, "spec": {}, "status": {}}],
    "/api/v1/services": [{"metadata": {"namespace": "bookinfo", "name": n}, "spec": {"selector": {"app": n}}}
                         for n in ("productpage", "reviews", "ratings")],
}


@pytest.fixture
def api(tmp_path, monkeypatch):
    jaeger = fakes.jaeger_api({"productpage.bookinfo": [page(f"t{i}", str(i)) for i in range(3)]})
    monkeypatch.setattr(app.state, "settings", dataclasses.replace(
        app.state.settings, allow_settings_writes=True, workflow_min_requests=3))
    monkeypatch.setattr(app.state, "workflows", WorkflowStore(str(tmp_path / "workflows.json")), raising=False)
    monkeypatch.setattr(app.state, "open_cluster", lambda: KubernetesClient(
        Connection(server="https://cluster.test", token="t"), 1.0, transport=fakes.kubernetes_api(CLUSTER)), raising=False)
    monkeypatch.setattr(app.state, "open_traces", lambda: JaegerTraceSource("http://jaeger.test", 1.0, transport=jaeger),
                        raising=False)
    return TestClient(app, base_url="http://localhost")


CHOICE = {"namespace": "bookinfo", "entryService": "productpage", "operation": "GET /product/{id}"}


# The client only names a workflow; what is saved is rebuilt from the traces by the server.
def test_saving_rebuilds_the_workflow_from_traces_and_keeps_its_evidence(api):
    [found] = api.get("/api/workflows/observed").json()["workflows"]
    assert (found["requests"], found["enough"], found["saved"]) == (3, True, False)

    saved = api.post("/api/workflows/observed", json=CHOICE).json()["workflow"]
    assert (saved["source"], saved["name"], saved["evidence"]["requests"]) == ("observed", "GET /product/{id}", 3)
    assert {s["service"]: s["role"] for s in saved["services"]} == {
        "productpage": "required", "reviews": "required", "ratings": "required"}
    # Calls are between application Services: the gateway above productpage is not one.
    assert [(c["caller"], c["callee"]) for c in saved["evidence"]["calls"]] == [
        ("productpage", "reviews"), ("reviews", "ratings")]

    assert api.get("/api/workflows/observed").json()["workflows"][0]["saved"] is True
    assert api.post("/api/workflows/observed", json=CHOICE).json()["error"]["code"] == "WORKFLOW_DUPLICATE"
    assert api.post("/api/workflows/observed", json={**CHOICE, "operation": "GET /admin"}).json()["error"]["code"] \
        == "WORKFLOW_NOT_OBSERVED"


def test_too_few_requests_cannot_be_saved(api, monkeypatch):
    monkeypatch.setattr(app.state, "settings", dataclasses.replace(app.state.settings, workflow_min_requests=4))
    assert api.post("/api/workflows/observed", json=CHOICE).json()["error"]["code"] == "WORKFLOW_TOO_FEW_REQUESTS"
    assert api.get("/api/workflows").json()["workflows"] == []

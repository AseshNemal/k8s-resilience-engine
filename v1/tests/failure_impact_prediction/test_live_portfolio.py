"""The portfolio page runs on the connected cluster's data: its reviewed workflows and observed placement.

Every request reads the (fake) cluster; nothing is generated. No reviewed workflow means no portfolio, said with a
stable code, never assumed workflows.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount

from app.main import app
from app.engine.workflow_dependency_modeling import service as workflow_service
from experiments.failure_impact_validation.portfolio_demo_app import PORTFOLIO_PATH, app as portfolio_app
from tests.failure_impact_prediction.test_failure_overview import shop_cluster, stub_sources, workflow

ROOT = Path(__file__).resolve().parents[2]
client = TestClient(app)
API = f"{PORTFOLIO_PATH}/api/live"


def test_the_product_mounts_the_portfolio_and_no_synthetic_route():
    mount = next(route for route in app.routes if isinstance(route, Mount) and route.path == PORTFOLIO_PATH)
    assert mount.app is portfolio_app
    paths = [route.path for route in portfolio_app.routes]
    assert not [path for path in paths if "synthetic" in path]
    assert {"/api/live/generate", "/api/live/fail-all", "/api/live/fail-one"} <= set(paths)


def test_the_inputs_are_the_reviewed_workflows_and_the_observed_placement(use_cluster, monkeypatch):
    use_cluster(shop_cluster())
    stub_sources(monkeypatch, [], [workflow("checkout", ["web", "db"])], reviewed_declared=True)

    body = client.post(f"{API}/generate", json={}).json()

    assert [w["workflowId"] for w in body["workflowArtifact"]["workflows"]] == ["checkout"]
    assert {n["name"] for n in body["deploymentGraph"]["nodes"]} == {"worker-1", "worker-2"}
    assert body["metadata"]["namespace"] == "shop"
    assert body["metadata"]["evidenceStatus"] == "LIVE_CLUSTER_TOPOLOGY_VIRTUAL_FAILURE"
    assert body["crossLayerArtifact"]["workflowCount"] == 1


def test_every_worker_is_failed_virtually_with_member_3s_evaluator(use_cluster, monkeypatch):
    use_cluster(shop_cluster())
    stub_sources(monkeypatch, [], [workflow("checkout", ["web", "db"])], reviewed_declared=True)

    body = client.post(f"{API}/fail-all", json={"namespace": "shop"}).json()

    results = {r["failedNode"]: r for r in body["resultArtifact"]["results"]}
    assert set(results) == {"worker-1", "worker-2"}
    assert results["worker-1"]["blastRadius"] == pytest.approx(100.0)     # db's only replica is on worker-1
    assert results["worker-2"]["blastRadius"] == pytest.approx(0.0)
    assert body["component4Handoff"]["invocationCount"] == 2


def test_one_worker_and_an_unknown_one(use_cluster, monkeypatch):
    use_cluster(shop_cluster())
    stub_sources(monkeypatch, [], [workflow("checkout", ["web", "db"])], reviewed_declared=True)

    one = client.post(f"{API}/fail-one", json={"failedNode": "worker-2"})
    unknown = client.post(f"{API}/fail-one", json={"failedNode": "nope"})

    assert one.status_code == 200 and one.json()["resultArtifact"]["evaluatedNodes"] == ["worker-2"]
    assert unknown.status_code == 422


def test_no_reviewed_workflow_is_a_coded_error_never_assumed_workflows(use_cluster, monkeypatch):
    use_cluster(shop_cluster())
    stub_sources(monkeypatch, [], [])

    response = client.post(f"{API}/generate", json={})

    assert response.status_code == 409 and response.json()["detail"]["code"] == "NO_REVIEWED_WORKFLOW"


def test_several_applications_are_never_chosen_between(use_cluster, monkeypatch):
    use_cluster(shop_cluster(("shop", "other")))
    stub_sources(monkeypatch, [], [workflow("checkout", ["web", "db"])], reviewed_declared=True)

    response = client.post(f"{API}/generate", json={})

    assert response.status_code == 409 and response.json()["detail"]["code"] == "APPLICATION_CHOICE_REQUIRED"


def test_the_portfolio_never_reads_sample_data(use_cluster, monkeypatch):
    use_cluster(shop_cluster())
    stub_sources(monkeypatch, [], [workflow("checkout", ["web", "db"])], reviewed_declared=True)
    monkeypatch.setattr(workflow_service, "get_sample_workflow", lambda *a, **k: pytest.fail("sample data used"), raising=False)
    import experiments.failure_impact_validation.run_disposable_portfolio_demo as synthetic
    monkeypatch.setattr(synthetic, "build_disposable_inputs", lambda *a, **k: pytest.fail("synthetic inputs used"))

    assert client.post(f"{API}/fail-all", json={}).status_code == 200


def test_the_pages_say_live_and_never_synthetic():
    page = (ROOT / "experiments/failure_impact_validation/templates/disposable_portfolio.html").read_text(encoding="utf-8")
    script = (ROOT / "experiments/failure_impact_validation/static/disposable_portfolio.js").read_text(encoding="utf-8")
    link = (ROOT / "app/templates/components/failure_impacts.html").read_text(encoding="utf-8")
    for text in (page, script, link):
        assert "synthetic" not in text.lower() and "invented" not in text.lower()
    assert "api/live/" in script and f'href="{PORTFOLIO_PATH}/"' in link

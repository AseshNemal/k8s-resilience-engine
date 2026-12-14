"""
Tests for Phase 5 Academic Validation Panel.
Component: Component 2 - Deployment Topology Modeling

The panel and its routes check the model against the CONNECTED cluster (a fake one here): Service -> Pod and
Pod -> Node against EndpointSlices, Pod -> Deployment against the API server's selector query. The stored KinD
recordings remain research evidence, tested through the engine below, and are never served by the product.
"""
import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.engine.deployment_topology_modeling.service import get_ground_truth_evaluation
from tests.support.fake_cluster import two_node_shop


@pytest.fixture
def client():
    return TestClient(app)


def test_academic_panel_rendered_in_html(client):
    response = client.get("/components/deployments")
    assert response.status_code == 200
    html = response.text

    assert 'id="academic-panel"' in html
    assert "MODEL VALIDATION (the cluster&#39;s own references, read now)" in html or \
        "MODEL VALIDATION (the cluster's own references, read now)" in html
    assert "Self-chosen target" in html
    assert "Model Accuracy &amp; Runtime Metrics" in html or "Model Accuracy & Runtime Metrics" in html
    assert 'id="stat-svc-pod-acc"' in html
    assert 'id="stat-pod-node-acc"' in html
    assert 'id="stat-owner-acc"' in html
    assert 'id="stat-conc-acc"' in html
    assert 'id="stat-latency-overhead"' not in html
    assert 'id="btn-copy-accuracy-json"' in html
    for measure in ("service_pod", "pod_node", "owner", "exposure"):
        assert f'data-measure="{measure}"' in html
    for cell in ("down_predicted_down", "down_predicted_up", "up_predicted_down", "up_predicted_up"):
        assert f'data-cell="{cell}"' in html
    # Nothing on the page offers results of another cluster.
    assert "Kind test cluster" not in html and "not your cluster" not in html


def test_accuracy_endpoint_checks_the_connected_cluster(client, use_cluster):
    use_cluster(two_node_shop())
    data = client.get("/api/deployments/benchmarks/accuracy", params={"namespace": "shop"}).json()

    assert data["service_pod_mapping_accuracy"] == pytest.approx(1.0)
    assert data["pod_node_mapping_accuracy"] == pytest.approx(1.0)
    assert data["owner_resolution_accuracy"] == pytest.approx(1.0)
    # Exposure needs a real node failure; without one it is unknown, never 100%.
    assert data["exposure_detection_accuracy"] is None and data["concentration_detection_accuracy"] is None
    assert data["is_statistically_sound"] is False


def test_ground_truth_endpoint_reports_counts_and_references(client, use_cluster):
    use_cluster(two_node_shop())
    data = client.get("/api/deployments/benchmarks/ground-truth", params={"namespace": "shop"}).json()

    assert data["ground_truth_source"] == "live" and data["namespace"] == "shop"
    assert data["pods_evaluated"] == 3 and data["services_evaluated"] == 2
    assert data["counts"] == {
        "service_pod": {"correct": 3, "compared": 3},
        "pod_node": {"correct": 3, "compared": 3},
        "owner": {"correct": 3, "compared": 3},
    }
    assert data["exposure"] is None and "recorded" in data["exposure_note"]
    assert set(data["references"]) == {"service_pod", "pod_node", "owner"}


def test_a_disagreement_with_the_cluster_is_counted_and_named(client, use_cluster):
    cluster = two_node_shop()
    # The endpoints controller says web-1 runs on worker-2 and backs no "db" pod: the model must not be scored as right.
    cluster.endpoint_slices = {"shop": [
        {"metadata": {"labels": {"kubernetes.io/service-name": "web"}},
         "endpoints": [{"targetRef": {"kind": "Pod", "name": "web-1"}, "nodeName": "worker-2"},
                       {"targetRef": {"kind": "Pod", "name": "web-2"}, "nodeName": "worker-2"}]},
    ]}
    use_cluster(cluster)
    data = client.get("/api/deployments/benchmarks/ground-truth", params={"namespace": "shop"}).json()

    assert data["counts"]["pod_node"] == {"correct": 1, "compared": 2}
    assert data["mismatches"]["pod_node"] == ["web-1"]
    assert data["counts"]["service_pod"] == {"correct": 2, "compared": 3}
    assert data["mismatches"]["service_pod"] == ["db-1"]


def test_an_unreadable_cluster_is_a_coded_error_not_stored_results(client, use_cluster):
    from app.integrations.kubernetes.client import NotConnectedError
    cluster = two_node_shop()
    cluster.error = NotConnectedError()
    use_cluster(cluster)
    response = client.get("/api/deployments/benchmarks/ground-truth", params={"namespace": "shop"})
    assert response.status_code >= 400 and response.json()["detail"]["code"] == "CLUSTER_NOT_CONNECTED"


# ---- the stored KinD recordings: research evidence, scored through the engine only -------------------------------

def test_the_stored_recordings_pool_to_their_sample_sizes():
    data = get_ground_truth_evaluation()
    sources = [r["source"].rsplit("/", 1)[-1] for r in data["recordings"]]
    assert "concentrated-baseline" in sources
    assert data["pods_evaluated"] == sum(r["pods"] for r in data["recordings"]) == 27
    assert data["failure_experiments"] == 4
    assert data["counts"]["exposure"] == {"correct": 13, "compared": 13}
    assert data["counts"]["owner"] == {"correct": 24, "compared": 24}
    assert data["exposure_confusion"] == {
        "down_predicted_down": 4, "down_predicted_up": 0, "up_predicted_up": 9, "up_predicted_down": 0}


def test_the_stored_bookinfo_recordings_on_their_own():
    data = get_ground_truth_evaluation("bookinfo-exp")
    assert all("bookinfo-exp" in r["source"] for r in data["recordings"])
    assert (data["pods_evaluated"], data["failure_experiments"]) == (24, 3)
    assert data["counts"]["exposure"] == {"correct": 12, "compared": 12}
    assert {c["service"] for c in data["exposure_checks"]} == {"details", "productpage", "ratings", "reviews"}


def test_the_baseline_recording_alone_is_unchanged():
    from app.engine.deployment_topology_modeling.ground_truth_evaluation import (
        KIND_CONCENTRATED_BASELINE, evaluate_snapshot)
    ev = evaluate_snapshot(KIND_CONCENTRATED_BASELINE)
    assert (ev.pods_evaluated, ev.services_evaluated, ev.failure_experiments) == (3, 1, 1)
    (check,) = ev.exposure_checks
    assert check["failed_nodes"] == ["resilience-research-worker"]
    assert check["predicted_available"] is False
    assert check["observed_available"] is False
    assert ev.certificate.owner_resolution_accuracy is None

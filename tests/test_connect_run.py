from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.connect import routes
from app.connect.run import Runner
from app.integrations.kubernetes.client import KubernetesClient
from app.integrations.kubernetes.kubeconfig import Connection
from app.integrations.status import ErrorCode, IntegrationError
from app.integrations.traces.jaeger import JaegerTraceSource
from tests import fakes

SETTINGS = replace(Settings.from_env(), jaeger_url="http://jaeger.test")


def service(namespace, name, selector=None):
    return {"metadata": {"namespace": namespace, "name": name}, "spec": {"selector": selector or {"app": name}}}


CLUSTER = {
    "/api/v1/nodes": [{"metadata": {"name": "worker-1", "labels": {}}, "status": {}}],
    "/api/v1/pods": [{"metadata": {"namespace": "bookinfo", "name": "reviews-1", "uid": "p1", "labels": {"app": "reviews"}},
                      "spec": {"nodeName": "worker-1"}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}],
    "/apis/apps/v1/replicasets": [],
    "/apis/apps/v1/deployments": [{"metadata": {"namespace": "bookinfo", "name": "reviews-v1", "uid": "d1"}, "spec": {}}],
    "/api/v1/services": [
        service("bookinfo", "productpage"),
        service("bookinfo", "reviews"),
        service("bookinfo", "ratings"),
        service("istio-system", "istiod"),
    ],
}
TRACE = fakes.jaeger_trace("t1", [("a", None, "productpage.bookinfo", "GET /productpage")])


def cluster():
    return KubernetesClient(Connection(server="https://cluster.test"), 1.0, transport=fakes.kubernetes_api(CLUSTER))


def traces():
    api = fakes.jaeger_api({"productpage.bookinfo": [TRACE], "reviews.bookinfo": []})
    return JaegerTraceSource("http://jaeger.test", 1.0, transport=api)


def statuses(run):
    return {check["id"]: check["status"] for check in run["checks"]}


def test_run_reports_each_check_and_trace_coverage():
    run = Runner(SETTINGS, cluster, traces).start(background=False)
    assert not run["running"]
    assert statuses(run) == {"cluster": "ok", "access": "ok", "applications": "ok", "tracing": "ok", "traces": "ok"}
    assert run["checks"][1]["facts"]["clusterUid"] == "uid-kube-system"
    assert any("Istio" in item for item in run["checks"][3]["items"])
    [bookinfo] = run["applications"]  # istio-system is a system namespace
    assert {row["service"]: row["state"] for row in bookinfo["services"]} == {
        "productpage": "producing",
        "ratings": "not_seen",
        "reviews": "stale",
    }
    assert run["workers"] == [{"name": "worker-1", "ready": None}]  # its readiness was not reported
    assert {row["service"]: row["pods"] for row in bookinfo["services"]} == {
        "productpage": [], "ratings": [], "reviews": [{"node": "worker-1", "ready": True}]}


def test_unreachable_cluster_skips_dependent_checks_and_invents_nothing():
    def unreachable():
        raise IntegrationError(ErrorCode.CLUSTER_UNREACHABLE, "the cluster cannot be reached")

    run = Runner(SETTINGS, unreachable, traces).start(background=False)
    assert statuses(run) == {"cluster": "failed", "access": "skipped", "applications": "skipped", "tracing": "ok", "traces": "ok"}
    assert run["applications"] == [] and run["workers"] == []
    assert run["checks"][0]["facts"] == {"code": "CLUSTER_UNREACHABLE"}


def test_the_selected_cluster_is_named_even_when_it_does_not_answer(tmp_path):
    def unreachable():
        raise IntegrationError(ErrorCode.CLUSTER_UNREACHABLE, "the cluster cannot be reached")

    config = tmp_path / "config"
    runner = Runner(replace(SETTINGS, kubeconfig=str(config)), unreachable, traces)
    assert runner.start(background=False)["context"] is None  # nothing is selected
    config.write_text("current-context: team-cluster")
    assert runner.start(background=False)["context"] == "team-cluster"


@pytest.mark.parametrize("busy, tracing, free", [
    (False, {"state": "off", "namespace": "shop"}, True), (True, {"state": "off", "namespace": None}, False),
    (False, {"state": "on", "namespace": "shop"}, False), (False, {"state": "turning-off", "namespace": "shop"}, False)])
def test_the_selection_is_held_while_work_runs_in_the_cluster(busy, tracing, free):
    state = SimpleNamespace(experiments=SimpleNamespace(busy=lambda: busy), tracing=SimpleNamespace(status=lambda uid: tracing))
    answer = routes.in_use("uid-1", SimpleNamespace(app=SimpleNamespace(state=state)))
    assert (answer["reason"] is None) is free

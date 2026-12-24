import pytest

from extension_v2.integrations.kubernetes.client import KubernetesClient
from extension_v2.integrations.kubernetes.kubeconfig import Connection
from extension_v2.integrations.status import ConnectionState, ErrorCode, IntegrationError
from extension_v2.tests import fakes

CONNECTION = Connection(server="https://cluster.test", token="t")

POD = {
    "metadata": {
        "namespace": "bookinfo",
        "name": "reviews-v1-abc",
        "labels": {"app": "reviews"},
        "ownerReferences": [{"kind": "ReplicaSet", "name": "reviews-v1-6f", "uid": "rs-1", "controller": True}],
    },
    "spec": {"nodeName": "worker-1"},
    "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]},
}


def client(objects=None, status=None) -> KubernetesClient:
    return KubernetesClient(CONNECTION, 1.0, transport=fakes.kubernetes_api(objects or {}, status=status))


def test_reads_objects_and_cluster_identity():
    nodes = [{"metadata": {"name": "worker-1", "labels": {}}, "status": {}}]
    with client({"/api/v1/pods": [POD], "/api/v1/nodes": nodes}) as kube:
        [pod] = kube.list_pods()
        [node] = kube.list_nodes()
        assert (pod.node, pod.ready, pod.owner.kind, pod.owner.uid) == ("worker-1", True, "ReplicaSet", "rs-1")
        assert node.ready is None  # not reported, so unknown rather than assumed
        assert kube.cluster_uid() == "uid-kube-system"


@pytest.mark.parametrize(
    "status, code, state",
    [
        (401, ErrorCode.CLUSTER_UNAUTHORIZED, ConnectionState.UNAUTHORIZED),
        (403, ErrorCode.CLUSTER_FORBIDDEN, ConnectionState.UNAUTHORIZED),
        (500, ErrorCode.CLUSTER_API_ERROR, ConnectionState.UNAVAILABLE),
    ],
)
def test_failures_are_reported_not_replaced(status, code, state):
    with client(status={"/api/v1/pods": status}) as kube, pytest.raises(IntegrationError) as caught:
        kube.list_pods()
    assert (caught.value.code, caught.value.state) == (code, state)


def test_missing_permissions_are_named():
    objects = {path: [] for path in ("/api/v1/nodes", "/api/v1/pods", "/apis/apps/v1/deployments", "/apis/apps/v1/replicasets")}
    with client(objects, status={"/api/v1/services": 403}) as kube:
        assert kube.missing_permissions() == ["services"]

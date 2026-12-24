from extension_v2.engine.topology.discovery import resolve
from extension_v2.engine.topology.placement_metrics import concentration
from extension_v2.integrations.kubernetes.models import Deployment, Node, OwnerRef, Pod, ReplicaSet, Service

NODES = [Node("w1", True, False, None), Node("w2", True, False, None)]
DEPLOYMENTS = [Deployment("shop", "reviews-v1", "d1", 2, {"app": "reviews"})]
REPLICASETS = [ReplicaSet("shop", "reviews-v1-abc", "rs1", OwnerRef("Deployment", "reviews-v1", "d1"))]
IN_RS = OwnerRef("ReplicaSet", "reviews-v1-abc", "rs1")


def pod(name, labels, node="w1", ready=True, owner=IN_RS, namespace="shop"):
    return Pod(namespace, name, node, "Running", ready, labels, owner)


# A Service's pods are those whose labels hold every selector pair; the Deployment comes from owner references.
def test_pods_resolve_through_selectors_and_owner_references():
    services = [Service("shop", "reviews", {"app": "reviews"}), Service("shop", "ghost", {"app": "ghost"})]
    pods = [
        pod("reviews-1", {"app": "reviews", "version": "v1"}),
        pod("reviews-2", {"app": "reviews"}, node="w2"),
        pod("other", {"app": "reviewsx"}),
        pod("bare", {"app": "reviews"}, node=None, owner=None),
        pod("elsewhere", {"app": "reviews"}, namespace="other"),
    ]
    topology = resolve("shop", services, pods, REPLICASETS, DEPLOYMENTS, NODES)
    ghost, reviews = topology.services
    assert [(p.name, p.node, p.workload) for p in reviews.pods] == [
        ("bare", None, None), ("reviews-1", "w1", "Deployment/reviews-v1"), ("reviews-2", "w2", "Deployment/reviews-v1")]
    assert ghost.pods == ()
    assert set(topology.unresolved) == {"Service ghost selects no pod", "pod bare has no owner",
                                        "pod bare is not scheduled on a node"}


def test_concentration_counts_only_ready_replicas():
    service = [Service("shop", "reviews", {"app": "reviews"})]
    def finding(*pods):
        return concentration(resolve("shop", service, list(pods), REPLICASETS, DEPLOYMENTS, NODES).services[0])
    labels = {"app": "reviews"}
    assert finding(pod("a", labels), pod("b", labels)) == "concentrated"
    assert finding(pod("a", labels), pod("b", labels, node="w2")) == "spread"
    assert finding(pod("a", labels), pod("b", labels, node="w2", ready=False)) == "single"
    assert finding(pod("a", labels, ready=False)) == "none"

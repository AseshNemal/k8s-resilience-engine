"""The trace switch writes to the user's cluster, so these pin what it may change and in what order; the
certificates and manifests must make a control plane that can start; proxy spans must reach the right
Service or stay unlinked; Explore must find entries and keep its probes out of discovery."""

import base64
import time
from types import SimpleNamespace

import pytest
from cryptography import x509

from app.integrations.kubernetes.client import KINDS, doc_path, object_path
from app.integrations.kubernetes.models import Deployment, Pod, Service
from app.integrations.traces.attribution import PodIndex, attribute
from app.integrations.traces.models import Span, Trace
from app.tracing import certs, manifests, routes
from app.tracing.switch import TraceSwitch
from app.workflows.explore import ExplorePlan, ExploreRun, links

UID = "uid-1"


# ---- certificates and manifests ----

def test_control_plane_gets_working_certificates_and_every_object_is_labelled():
    made = certs.generate()
    docs = manifests.crds() + manifests.control_plane(made) + manifests.collector("host.docker.internal:4327")
    assert all(d["kind"] in KINDS for d in docs), "the switch can write only kinds the client knows"
    assert all(d["metadata"]["labels"]["app.kubernetes.io/managed-by"] == "resilience-v2-tracing" for d in docs)

    anchor = x509.load_pem_x509_certificate(made.trust_anchor.encode())
    issuer = x509.load_pem_x509_certificate(made.issuer.cert_pem.encode())
    issuer.verify_directly_issued_by(anchor)
    assert issuer.extensions.get_extension_for_class(x509.BasicConstraints).value.ca

    by_name = {(d["kind"], d["metadata"]["name"]): d for d in docs}
    for kind in ("MutatingWebhookConfiguration", "ValidatingWebhookConfiguration"):
        for (k, _), doc in by_name.items():
            if k != kind:
                continue
            for hook in doc["webhooks"]:
                service = hook["clientConfig"]["service"]["name"]
                bundle = x509.load_pem_x509_certificate(base64.b64decode(hook["clientConfig"]["caBundle"]))
                secret = by_name[("Secret", f"{service}-k8s-tls")]
                served = x509.load_pem_x509_certificate(base64.b64decode(secret["data"]["tls.crt"]))
                assert served == bundle
                names = served.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                assert names.get_values_for_type(x509.DNSName) == [f"{service}.linkerd.svc"]
    assert by_name[("ConfigMap", "linkerd-identity-trust-roots")]["data"]["ca-bundle.crt"] == made.trust_anchor
    assert "host.docker.internal:4327" in by_name[("ConfigMap", "collector-config")]["data"]["config.yaml"]
    assert ("Secret", "linkerd-config-overrides") not in by_name
    assert not any(d["kind"] == "CronJob" for d in docs), "the heartbeat that reports to Buoyant stays off"


def test_bundled_manifests_hold_no_keys():
    for doc in manifests.skeleton():
        if doc["kind"] == "Secret":
            assert all(value == "" for value in (doc.get("data") or {}).values())


# ---- the switch, against an in-memory cluster ----

class FakeCluster:
    """Objects by API path. Deployments roll out at once; every write is recorded in order."""

    def __init__(self, app_deployments=("details", "productpage"), extra=None):
        self.objects = {object_path("v1", "Namespace", "shop"): {"metadata": {"name": "shop"}}}
        for name in app_deployments:
            self.objects[object_path("apps/v1", "Deployment", name, "shop")] = self._deployment(name, "shop", 1)
        self.objects.update(extra or {})
        self.writes: list[tuple[str, str]] = []

    @staticmethod
    def _deployment(name, namespace, replicas):
        return {"metadata": {"name": name, "namespace": namespace, "generation": 1},
                "spec": {"replicas": replicas, "template": {"metadata": {}}},
                "status": {"observedGeneration": 1, "replicas": replicas, "updatedReplicas": replicas,
                           "availableReplicas": replicas}}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cluster_uid(self):
        return UID

    def get_object(self, path):
        return self.objects.get(path)

    def apply(self, doc):
        path = doc_path(doc)
        self.writes.append(("apply", path))
        if doc["kind"] == "Deployment":
            replicas = doc["spec"].get("replicas", 1)
            doc = {**doc, "status": {"observedGeneration": 1, "replicas": replicas, "updatedReplicas": replicas,
                                     "availableReplicas": replicas}, "metadata": {**doc["metadata"], "generation": 1}}
        self.objects[path] = doc
        return doc

    def merge_patch(self, path, patch):
        self.writes.append(("patch", path))
        found = self.objects.get(path)
        if found is None:
            return None
        if "replicas" in patch.get("spec", {}):
            found["spec"]["replicas"] = patch["spec"]["replicas"]
            found["status"].update(replicas=patch["spec"]["replicas"], updatedReplicas=patch["spec"]["replicas"],
                                   availableReplicas=patch["spec"]["replicas"])
        annotations = patch.get("metadata", {}).get("annotations")
        if annotations:
            found.setdefault("metadata", {}).setdefault("annotations", {}).update(annotations)
        return found

    def delete(self, path):
        self.writes.append(("delete", path))
        return self.objects.pop(path, None) is not None

    def list_pod_containers(self, namespace):
        return [["collector", "linkerd-proxy"]] if namespace == "resilience-tracing" else []

    def list_deployments(self, namespace=None):
        prefix = f"/apis/apps/v1/namespaces/{namespace}/deployments/"
        return [Deployment(namespace, p[len(prefix):], "u", 1) for p in self.objects if p.startswith(prefix)]


def _switch(cluster, tmp_path, **kw):
    return TraceSwitch(lambda: cluster, str(tmp_path / "tracing.json"), "host.docker.internal:4327",
                       kw.pop("idle", 1800), sleep=lambda s: None, **kw)


def _wait(switch):
    for _ in range(500):
        if switch.operation and switch.operation.state != "running":
            return switch.operation
        time.sleep(0.01)
    raise AssertionError("operation did not finish")


def test_on_needs_consent_and_writes_nothing_without_it(tmp_path):
    cluster = FakeCluster()
    switch = _switch(cluster, tmp_path)
    op = _wait_begin(switch, "on")
    assert op.state == "failed" and "consent" in op.error
    assert cluster.writes == []


def _wait_begin(switch, kind, namespace="shop"):
    switch.begin(kind, UID, namespace)
    return _wait(switch)


def test_on_then_off_leaves_nothing_running_and_restarts_only_the_application(tmp_path):
    cluster = FakeCluster()
    switch = _switch(cluster, tmp_path)
    switch.consent(UID)
    op = _wait_begin(switch, "on")
    assert op.state == "done", op.error
    assert switch.status(UID)["state"] == "on"
    shop_ns = object_path("v1", "Namespace", "shop")
    assert cluster.objects[shop_ns]["metadata"]["annotations"]["linkerd.io/inject"] == "enabled"
    restarts = [p for w, p in cluster.writes if w == "patch" and "/namespaces/shop/deployments/" in p]
    assert sorted(restarts) == sorted(object_path("apps/v1", "Deployment", n, "shop") for n in ("details", "productpage"))
    # No object of the application is applied or deleted: only its namespace mark and restart annotations.
    assert not [p for w, p in cluster.writes if w in ("apply", "delete") and "/namespaces/shop/" in p]
    applied = [p for w, p in cluster.writes if w == "apply"]
    first_hook = min(i for i, p in enumerate(applied) if "webhookconfigurations" in p)
    assert all("resilience-tracing" not in p for p in applied[:first_hook]), "the collector comes after the injector"
    assert all("/namespaces/linkerd/" not in p for p in applied[first_hook:]), "webhooks after the control plane"

    cluster.writes.clear()
    op = _wait_begin(switch, "off", None)
    assert op.state == "done", op.error
    assert cluster.objects[shop_ns]["metadata"]["annotations"]["linkerd.io/inject"] is None
    plane = [(n, name) for n, name in manifests.deployments(manifests.skeleton())]
    assert all(cluster.objects[object_path("apps/v1", "Deployment", name, n)]["spec"]["replicas"] == 0 for n, name in plane)
    assert not any("webhookconfigurations" in p for p in cluster.objects), "no pod creation waits on a parked webhook"
    assert switch.status(UID)["state"] == "off"


def test_kinds_the_cluster_already_had_are_never_applied_or_removed(tmp_path):
    theirs = manifests.crds()[0]
    path = doc_path(theirs)
    cluster = FakeCluster(extra={path: {"metadata": {"name": theirs["metadata"]["name"], "labels": {}}}})
    switch = _switch(cluster, tmp_path)
    switch.consent(UID)
    assert _wait_begin(switch, "on").state == "done"
    assert ("apply", path) not in cluster.writes
    assert _wait_begin(switch, "remove", None).state == "done"
    assert path in cluster.objects and ("delete", path) not in cluster.writes
    assert not any(p.startswith("/apis/apps/v1/namespaces/linkerd/") for p in cluster.objects)


@pytest.mark.parametrize("server, allowed", [
    ("https://127.0.0.1:6443", True), ("https://kubernetes.docker.internal:6443", True),
    ("https://abc.eu-west-1.eks.amazonaws.com", False), ("https://192.168.1.20:6443", False)])
def test_on_is_refused_where_traces_cannot_arrive(tmp_path, monkeypatch, server, allowed):
    config = tmp_path / "config"
    config.write_text(f"""{{current-context: c, contexts: [{{name: c, context: {{cluster: c}}}}], clusters: [{{name: c, cluster: {{server: "{server}"}}}}]}}""")
    begun = []
    switch = SimpleNamespace(status=lambda uid: {"consented": True, "state": "off", "namespace": None}, begin=lambda *a: begun.append(a) or True)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        tracing=switch, experiments=SimpleNamespace(busy=lambda: False),
        settings=SimpleNamespace(allow_settings_writes=True, kubeconfig=str(config), tracing_otlp_endpoint="host.docker.internal:4327"))))
    monkeypatch.setattr(routes.workflow_routes, "_read_applications", lambda _: (UID, {"shop": []}))

    answer = routes.turn_on(routes.TurnOn(namespace="shop", consent=True), request)

    assert answer["ok"] is allowed and bool(begun) is allowed
    assert (routes.status(request)["blocked"] is None) is allowed


def test_a_cluster_with_another_mesh_is_refused_unchanged(tmp_path):
    istiod = object_path("apps/v1", "Deployment", "istiod", "istio-system")
    cluster = FakeCluster(extra={istiod: FakeCluster._deployment("istiod", "istio-system", 1)})
    switch = _switch(cluster, tmp_path)
    switch.consent(UID)
    op = _wait_begin(switch, "on")
    assert op.state == "failed" and "mesh" in op.error
    assert cluster.writes == []


def test_off_and_remove_never_touch_an_object_with_our_name_that_is_not_ours(tmp_path):
    cluster = FakeCluster()
    switch = _switch(cluster, tmp_path)
    assert _wait_begin(switch, "remove", None).state == "failed", "nothing installed, nothing removed"
    switch.consent(UID)
    assert _wait_begin(switch, "on").state == "done"
    # Someone installs their own Deployment under one of our names while tracing is on.
    name, namespace = manifests.deployments(manifests.skeleton())[0]
    path = object_path("apps/v1", "Deployment", name, namespace)
    cluster.objects[path] = FakeCluster._deployment(name, namespace, 2)
    cluster.writes.clear()
    assert _wait_begin(switch, "remove", None).state == "done"
    assert cluster.objects[path]["spec"]["replicas"] == 2
    assert not [w for w in cluster.writes if w[1] == path]

    taken = FakeCluster(extra={object_path("v1", "Namespace", "resilience-tracing"): {"metadata": {"name": "resilience-tracing"}}})
    (tmp_path / "other").mkdir()
    other = _switch(taken, tmp_path / "other")
    other.consent(UID)
    op = _wait_begin(other, "on")
    assert op.state == "failed" and "not ours" in op.error and taken.writes == []


def test_idle_tracing_turns_itself_off(tmp_path):
    now = [1000.0]
    cluster = FakeCluster()
    switch = _switch(cluster, tmp_path, idle=60, clock=lambda: now[0])
    switch.consent(UID)
    assert _wait_begin(switch, "on").state == "done"
    now[0] += 30
    switch.check_idle()
    assert switch.operation.kind == "on"
    now[0] += 61
    switch.check_idle()
    op = _wait(switch)
    assert (op.kind, op.reason, op.state) == ("off", "idle", "done")


# ---- Mesh Span Attribution ----

def _span(span_id, parent, service, uid=None, name=None):
    return Span("t", span_id, parent, service, "op", "server", 0, 1, False, {}, uid, name)


def test_proxy_spans_get_the_one_service_that_selects_their_pod():
    index = PodIndex(lambda: None)
    pods = [Pod("shop", "web-abc", "n1", "Running", True, {"app": "web"}, uid="u-web"),
            Pod("shop", "both-xyz", "n1", "Running", True, {"app": "both"}, uid="u-both")]
    services = [Service("shop", "web", {"app": "web"}), Service("shop", "b1", {"app": "both"}),
                Service("shop", "b2", {"app": "both"})]
    index.build(pods, services)
    index._read_at = 1e18  # built by hand; never read the cluster
    index._clock = lambda: 1e18
    trace = Trace("t", (_span("1", None, "linkerd-proxy", "u-web"), _span("2", "1", "linkerd-proxy", None, "web-abc"),
                        _span("3", "2", "linkerd-proxy", "u-both"), _span("4", "3", "linkerd-proxy", "u-gone"),
                        _span("5", "4", "payments")))
    [result] = attribute([trace], index)
    assert [s.service for s in result.spans] == ["web.shop", "web.shop", "linkerd-proxy", "linkerd-proxy", "payments"]


# ---- Explore ----

def test_links_drop_the_proxy_prefix_and_skip_what_a_crawler_must_not_follow():
    prefix = "/api/v1/namespaces/shop/services/web:80/proxy"
    page = (f'<a href="{prefix}/products?u=1">a</a> <a href="cart">b</a> <a href="/logout">c</a> '
            f'<a href="/static/app.css">d</a> <a href="https://other.example/x">e</a> <a href="#top">f</a> '
            f'<a href="/../etc">g</a> <a href="/products?u=1">dup</a>')
    assert links(page, "/shop/", prefix) == ["/products?u=1", "/shop/cart"]


def test_explore_finds_the_entry_crawls_it_and_marks_only_probes_and_crawls():
    pages = {("web", "/"): (200, "text/html", '<a href="/list">x</a>'),
             ("web", "/list"): (200, "text/html", '<a href="/">home</a>'),
             ("api", "/"): (200, "text/html", "api docs")}
    sent = []

    def fetch(service, port, path, headers):
        sent.append((service, path, headers["traceparent"].split("-")[1]))
        return pages.get((service, path), (404, "text/plain", ""))

    run = ExploreRun(ExplorePlan(namespace="shop", rounds=3))
    run.run([("api", [80]), ("db", [5432]), ("web", [80])], fetch, callees=lambda ids: {"api"}, sleep=lambda s: None)
    assert run.phase == "done"
    assert run.entries == [{"service": "web", "port": 80}], "a Service another one calls is not an entry"
    assert [p["path"] for p in run.pages] == ["/", "/list"]
    journeys = sent[-6:]
    assert [(s, p) for s, p, _ in journeys] == [("web", "/"), ("web", "/list")] * 3
    assert not {t for _, _, t in journeys} & run.probe_ids
    assert {t for _, _, t in sent[:-6]} == run.probe_ids


@pytest.mark.parametrize("called", [{"web"}])
def test_explore_without_an_entry_says_so(called):
    run = ExploreRun(ExplorePlan(namespace="shop"))
    run.run([("web", [80])], lambda *a: (200, "text/html", ""), callees=lambda ids: called, sleep=lambda s: None)
    assert run.phase == "done" and run.error and run.pages == []

from extension_v2.integrations.kubernetes.models import Service
from extension_v2.integrations.traces.jaeger import JaegerTraceSource
from extension_v2.integrations.traces.matcher import match_services
from extension_v2.tests import fakes

PRODUCTPAGE = fakes.jaeger_trace(
    "t1",
    [
        ("a", None, "productpage.bookinfo", "GET /productpage"),
        ("b", "a", "reviews.bookinfo", "GET /reviews/0"),
    ],
)


def test_reads_distinct_traces_with_parents_and_services():
    # The same trace is returned for both services; it must be counted once.
    api = fakes.jaeger_api({"productpage.bookinfo": [PRODUCTPAGE], "reviews.bookinfo": [PRODUCTPAGE]})
    with JaegerTraceSource("http://jaeger.test", 1.0, transport=api) as source:
        batch = source.read_traces(lookback_seconds=3600, max_services=1, per_service=10)
    assert batch.services == ("productpage.bookinfo", "reviews.bookinfo")  # Jaeger's own service excluded
    assert batch.skipped_services == ("reviews.bookinfo",)
    [trace] = batch.traces
    root, child = trace.spans
    assert (root.parent_id, root.service, root.kind) == (None, "productpage.bookinfo", "server")
    assert (child.parent_id, child.service) == ("a", "reviews.bookinfo")


def test_services_match_by_exact_or_istio_name_only():
    services = [Service("bookinfo", "reviews"), Service("bookinfo", "details"), Service("shop", "cart")]
    matches = match_services(["reviews.bookinfo", "details", "cartservice"], services)
    assert matches == {
        ("bookinfo", "reviews"): "reviews.bookinfo",
        ("bookinfo", "details"): "details",
        ("shop", "cart"): None,
    }

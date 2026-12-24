"""The objects the trace switch applies, in apply order, with this cluster's certificates filled in.

The files in ``manifests/`` are rendered by ``scripts/render_tracing_manifests.py`` from the pinned Linkerd
release with every generated certificate removed. Every object gets the label ``MANAGED_BY`` so that removal
deletes only what this switch made.
"""

import base64
import gzip
from functools import cache
from pathlib import Path

import yaml

from extension_v2.tracing.certs import LinkerdCertificates

FOLDER = Path(__file__).parent / "manifests"
MANAGED_BY = {"app.kubernetes.io/managed-by": "resilience-v2-tracing"}
LINKERD_NAMESPACE = "linkerd"
COLLECTOR_NAMESPACE = "resilience-tracing"
WEBHOOK_SECRETS = {f"{service}-k8s-tls": service for service in
                   ("linkerd-proxy-injector", "linkerd-sp-validator", "linkerd-policy-validator")}


@cache
def _load(name: str) -> tuple[str, ...]:
    """Each object as YAML text, so every caller gets fresh dictionaries to change."""
    path = FOLDER / name
    text = gzip.decompress(path.read_bytes()).decode() if name.endswith(".gz") else path.read_text()
    return tuple(yaml.safe_dump(doc) for doc in yaml.safe_load_all(text) if doc)


def _docs(name: str) -> list[dict]:
    return [yaml.safe_load(text) for text in _load(name)]


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def _label(doc: dict) -> dict:
    doc.setdefault("metadata", {}).setdefault("labels", {}).update(MANAGED_BY)
    return doc


def crds() -> list[dict]:
    """Gateway API route kinds Linkerd watches, then Linkerd's own kinds."""
    return [_label(d) for d in _docs("gateway-crds.yaml.gz") + _docs("linkerd-crds.yaml.gz")]


def control_plane(certs: LinkerdCertificates) -> list[dict]:
    docs = _docs("linkerd-control-plane.yaml.gz")
    for doc in docs:
        kind, name = doc["kind"], doc["metadata"]["name"]
        if kind == "Secret" and name == "linkerd-identity-issuer":
            doc["data"] = {"crt.pem": _b64(certs.issuer.cert_pem), "key.pem": _b64(certs.issuer.key_pem)}
        elif kind == "Secret" and name in WEBHOOK_SECRETS:
            pair = certs.webhooks[WEBHOOK_SECRETS[name]]
            doc["data"] = {"tls.crt": _b64(pair.cert_pem), "tls.key": _b64(pair.key_pem)}
        elif kind.endswith("WebhookConfiguration"):
            for hook in doc["webhooks"]:
                hook["clientConfig"]["caBundle"] = _b64(certs.webhooks[hook["clientConfig"]["service"]["name"]].cert_pem)
        elif kind == "ConfigMap" and name == "linkerd-identity-trust-roots":
            doc["data"]["ca-bundle.crt"] = certs.trust_anchor
        elif kind == "ConfigMap" and name == "linkerd-config":
            values = yaml.safe_load(doc["data"]["values"])
            values["identityTrustAnchorsPEM"] = certs.trust_anchor
            values["identity"]["issuer"]["tls"]["crtPEM"] = certs.issuer.cert_pem
            doc["data"]["values"] = yaml.safe_dump(values, sort_keys=False)
        _label(doc)
    return docs


def collector(otlp_endpoint: str) -> list[dict]:
    docs = _docs("collector.yaml")
    for doc in docs:
        if doc["kind"] == "ConfigMap":
            doc["data"]["config.yaml"] = doc["data"]["config.yaml"].replace("OTLP_ENDPOINT", otlp_endpoint)
        _label(doc)
    return docs


def skeleton() -> list[dict]:
    """The control plane and collector objects without certificates: enough to find, scale or delete them."""
    return [_label(d) for d in _docs("linkerd-control-plane.yaml.gz") + _docs("collector.yaml")]


def deployments(docs: list[dict]) -> list[tuple[str, str]]:
    return [(d["metadata"]["namespace"], d["metadata"]["name"]) for d in docs if d["kind"] == "Deployment"]

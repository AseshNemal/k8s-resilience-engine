"""Regenerate the manifests the trace switch applies (``extension_v2/tracing/manifests/``).

Needs the ``linkerd`` CLI of the pinned version on PATH (or ``LINKERD``) and the Gateway API release file.
The cluster is not contacted. Every certificate and key the CLI generates is removed: the trace switch
creates its own for each cluster when it turns tracing on, so no key is ever stored in the repository.

    python extension_v2/scripts/render_tracing_manifests.py path/to/gateway-api-standard-install.yaml
"""

import gzip
import os
import subprocess
import sys
from pathlib import Path

import yaml

LINKERD_VERSION = "edge-26.12.4"
GATEWAY_CRDS = ("httproutes", "grpcroutes", "tcproutes", "tlsroutes")
"""The Gateway API kinds Linkerd's policy controller watches; the other kinds are not needed."""
COLLECTOR = "collector.resilience-tracing.svc.cluster.local:4317"
OUT = Path(__file__).resolve().parents[1] / "tracing" / "manifests"
CERT_SECRETS = {"linkerd-identity-issuer", "linkerd-proxy-injector-k8s-tls", "linkerd-sp-validator-k8s-tls",
                "linkerd-policy-validator-k8s-tls"}


def linkerd(*args: str) -> str:
    cli = os.environ.get("LINKERD", "linkerd")
    version = subprocess.run([cli, "version", "--client", "--short"], check=True, capture_output=True, text=True).stdout.strip()
    if version != LINKERD_VERSION:
        sys.exit(f"linkerd CLI is {version}, expected {LINKERD_VERSION}")
    return subprocess.run([cli, *args, "--ignore-cluster"], check=True, capture_output=True, text=True).stdout


def strip_certificates(doc: dict) -> dict | None:
    kind, name = doc["kind"], doc["metadata"]["name"]
    if name == "linkerd-config-overrides":
        return None  # only `linkerd upgrade` reads it, and it holds the issuer key
    if kind == "Secret" and name in CERT_SECRETS:
        doc["data"] = {key: "" for key in doc.get("data") or {}}
    if kind.endswith("WebhookConfiguration"):
        for hook in doc["webhooks"]:
            hook["clientConfig"]["caBundle"] = ""
    if kind == "ConfigMap" and name == "linkerd-identity-trust-roots":
        doc["data"]["ca-bundle.crt"] = ""
    if kind == "ConfigMap" and name == "linkerd-config":
        values = yaml.safe_load(doc["data"]["values"])
        values["identityTrustAnchorsPEM"] = ""
        values["identity"]["issuer"]["tls"]["crtPEM"] = ""
        doc["data"]["values"] = yaml.safe_dump(values, sort_keys=False)
    return doc


def write(name: str, docs: list[dict]) -> None:
    text = yaml.safe_dump_all(docs, sort_keys=False)
    with gzip.open(OUT / name, "wt", encoding="utf-8") as handle:
        handle.write(text)
    print(f"{name}: {len(docs)} objects, {len(text) // 1024} KiB")


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    gateway = [d for d in yaml.safe_load_all(Path(sys.argv[1]).read_text()) if d]
    write("gateway-crds.yaml.gz", [d for d in gateway if d["kind"] == "CustomResourceDefinition"
                                   and d["metadata"]["name"].split(".")[0] in GATEWAY_CRDS])
    write("linkerd-crds.yaml.gz", [d for d in yaml.safe_load_all(linkerd("install", "--crds")) if d])
    control_plane = linkerd(
        "install", "--registry", "ghcr.io/linkerd", "--disable-heartbeat",
        "--set", "proxy.tracing.enabled=true", "--set", "proxy.tracing.protocol=opentelemetry",
        "--set", f"proxy.tracing.collector.endpoint={COLLECTOR}",
        "--set", "proxy.tracing.collector.meshIdentity.serviceAccountName=collector",
        "--set", "proxy.tracing.collector.meshIdentity.namespace=resilience-tracing",
    )
    write("linkerd-control-plane.yaml.gz",
          [d for d in (strip_certificates(doc) for doc in yaml.safe_load_all(control_plane) if doc) if d])


if __name__ == "__main__":
    main()

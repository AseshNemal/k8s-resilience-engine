"""Kubernetes API client.

Reads with GET: the API, and the API server's Service proxy for test traffic. Writes (server-side apply,
merge patch, delete) exist only for the trace switch (``app.tracing``) and for applying or resetting
a recommendation (``app.validation``), both at the user's request; nothing else calls them. The credential goes only to the server the kubeconfig
names: no redirects are followed and no environment settings (proxies, ``.netrc``, extra CA files) are read.
"""

import os
import shutil
import ssl
import stat
import tempfile
from typing import Any, Callable, TypeVar
from urllib.parse import quote

import httpx

from app.config import Settings
from app.integrations.kubernetes import kubeconfig, models
from app.integrations.kubernetes.kubeconfig import Connection
from app.integrations.status import ErrorCode, IntegrationError

T = TypeVar("T")
PAGE_SIZE = 500

# (name shown to the user, path of a cluster-wide list) for every read the engine needs.
REQUIRED_READS = (
    ("nodes", "/api/v1/nodes"),
    ("pods", "/api/v1/pods"),
    ("services", "/api/v1/services"),
    ("deployments", "/apis/apps/v1/deployments"),
    ("replicasets", "/apis/apps/v1/replicasets"),
)
KUBE_SYSTEM_PATH = "/api/v1/namespaces/kube-system"
FIELD_MANAGER = "resilience-v2"
WRITE_TIMEOUT = 30.0
"""Writes can wait on admission webhooks and large kinds; reads keep the configured timeout."""
MAX_PAGE_BYTES = 512 * 1024
"""Explore reads at most this much of a page to find its links."""

# kind → (plural, namespaced) for every kind the engine writes.
KINDS = {
    "Namespace": ("namespaces", False),
    "ServiceAccount": ("serviceaccounts", True),
    "ConfigMap": ("configmaps", True),
    "Secret": ("secrets", True),
    "Service": ("services", True),
    "Deployment": ("deployments", True),
    "HorizontalPodAutoscaler": ("horizontalpodautoscalers", True),
    "Role": ("roles", True),
    "RoleBinding": ("rolebindings", True),
    "ClusterRole": ("clusterroles", False),
    "ClusterRoleBinding": ("clusterrolebindings", False),
    "MutatingWebhookConfiguration": ("mutatingwebhookconfigurations", False),
    "ValidatingWebhookConfiguration": ("validatingwebhookconfigurations", False),
    "CustomResourceDefinition": ("customresourcedefinitions", False),
}


def object_path(api_version: str, kind: str, name: str, namespace: str | None = None) -> str:
    """The API path of one object; a kind outside ``KINDS`` is refused."""
    if kind not in KINDS:
        raise IntegrationError(ErrorCode.CLUSTER_API_ERROR, f"the engine does not write {kind} objects")
    plural, namespaced = KINDS[kind]
    group = "/api/v1" if api_version == "v1" else f"/apis/{api_version}"
    if namespaced and not namespace:
        raise IntegrationError(ErrorCode.CLUSTER_API_ERROR, f"{kind} {name} needs a namespace")
    scope = f"/namespaces/{quote(namespace, safe='')}" if namespaced else ""
    return f"{group}{scope}/{plural}/{quote(name, safe='')}"


def doc_path(doc: dict) -> str:
    meta = doc.get("metadata") or {}
    return object_path(doc["apiVersion"], doc["kind"], meta["name"], meta.get("namespace"))


def _ssl_context(connection: Connection) -> ssl.SSLContext:
    try:
        if connection.ca_data:
            context = ssl.create_default_context(cadata=connection.ca_data.decode("ascii"))
        else:
            context = ssl.create_default_context()
        # Python 3.13 enables strict X.509 checks that reject the CA certificates kubeadm and kind issue
        # (no authority key identifier). The chain and host name are still verified.
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        if connection.cert_data and connection.key_data:
            _load_client_certificate(context, connection.cert_data, connection.key_data)
    except (ssl.SSLError, UnicodeDecodeError, ValueError, OSError):
        raise IntegrationError(
            ErrorCode.KUBECONFIG_INVALID, "the certificate authority or client certificate is not valid"
        ) from None
    return context


def _load_client_certificate(context: ssl.SSLContext, cert: bytes, key: bytes) -> None:
    """``load_cert_chain`` accepts only file paths, so the pair is written to a private folder and removed."""
    folder = tempfile.mkdtemp(prefix="kube-")
    try:
        os.chmod(folder, stat.S_IRWXU)
        paths = []
        for name, data in (("client.crt", cert), ("client.key", key)):
            path = os.path.join(folder, name)
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
                handle.write(data)
            paths.append(path)
        context.load_cert_chain(*paths)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class KubernetesClient:
    """Use as a context manager, or call ``close``."""

    def __init__(self, connection: Connection, timeout: float, *, transport: httpx.BaseTransport | None = None) -> None:
        headers = {"Accept": "application/json"}
        if connection.token:
            headers["Authorization"] = f"Bearer {connection.token}"
        # tls-server-name is the name the certificate is checked against; httpx sends it as SNI.
        self._extensions = {"sni_hostname": connection.tls_server_name} if connection.tls_server_name else None
        self._http = httpx.Client(
            base_url=connection.server,
            headers=headers,
            timeout=timeout,
            verify=_ssl_context(connection),
            transport=transport,
            trust_env=False,
            follow_redirects=False,
        )

    def __enter__(self) -> "KubernetesClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _send(self, method: str, path: str, *, params: dict | None = None, json: Any = None,
              content_type: str | None = None, missing_ok: bool = False) -> Any:
        """The JSON answer; ``None`` for a 404 when ``missing_ok``."""
        headers = {"Content-Type": content_type} if content_type else None
        try:
            response = self._http.request(method, path, params=params, json=json, headers=headers,
                                          extensions=self._extensions,
                                          **({} if method == "GET" else {"timeout": WRITE_TIMEOUT}))
        except (httpx.TransportError, ssl.SSLError, OSError) as error:
            raise IntegrationError(
                ErrorCode.CLUSTER_UNREACHABLE, f"the cluster cannot be reached ({type(error).__name__})"
            ) from None
        if response.status_code == 401:
            raise IntegrationError(ErrorCode.CLUSTER_UNAUTHORIZED, "the cluster rejected the credential")
        if response.status_code == 403:
            verb = "read" if method == "GET" else "change"
            raise IntegrationError(ErrorCode.CLUSTER_FORBIDDEN, f"the credential may not {verb} {path}")
        if response.status_code == 404 and missing_ok:
            return None
        if not response.is_success:
            detail = ""
            try:
                detail = f": {response.json().get('message', '')}"[:300]
            except ValueError:
                pass
            raise IntegrationError(ErrorCode.CLUSTER_API_ERROR, f"the cluster answered HTTP {response.status_code}{detail}")
        try:
            return response.json()
        except ValueError:
            raise IntegrationError(ErrorCode.CLUSTER_API_ERROR, "the cluster answered with invalid JSON") from None

    def _get(self, path: str, params: dict | None = None) -> Any:
        return self._send("GET", path, params=params)

    # ---- writes: the trace switch and the recommendation being validated ----

    def get_object(self, path: str) -> dict | None:
        return self._send("GET", path, missing_ok=True)

    def list_pod_containers(self, namespace: str) -> list[list[str]]:
        """Container names of each running pod in ``namespace``, init containers included (a proxy injected as
        a native sidecar is one): to check a proxy was injected."""
        body = self._get(self._scoped("/api/v1", "pods", namespace))
        return [[c.get("name", "") for key in ("initContainers", "containers") for c in (item.get("spec") or {}).get(key) or []]
                for item in body.get("items") or []
                if (item.get("status") or {}).get("phase") == "Running" and not (item.get("metadata") or {}).get("deletionTimestamp")]

    def apply(self, doc: dict) -> dict:
        """Server-side apply: create the object or bring the fields this engine owns to ``doc``."""
        return self._send("PATCH", doc_path(doc), params={"fieldManager": FIELD_MANAGER, "force": "true"},
                          json=doc, content_type="application/apply-patch+yaml")

    def merge_patch(self, path: str, patch: dict, *, dry_run: bool = False) -> dict | None:
        """``None`` when the object no longer exists. ``dry_run``: the API server checks it and stores nothing."""
        return self._send("PATCH", path, params={"dryRun": "All"} if dry_run else None, json=patch, content_type="application/merge-patch+json", missing_ok=True)

    def delete(self, path: str) -> bool:
        """``False`` when the object did not exist."""
        return self._send("DELETE", path, params={"propagationPolicy": "Background"}, missing_ok=True) is not None

    def _list(self, path: str, parse: Callable[[dict], T]) -> list[T]:
        items: list[T] = []
        params = {"limit": PAGE_SIZE}
        while True:
            body = self._get(path, params)
            if not isinstance(body, dict) or not isinstance(body.get("items"), list):
                raise IntegrationError(ErrorCode.CLUSTER_API_ERROR, f"unexpected answer for {path}")
            items.extend(parse(item) for item in body["items"])
            token = (body.get("metadata") or {}).get("continue")
            if not token:
                return items
            params = {"limit": PAGE_SIZE, "continue": token}

    @staticmethod
    def _scoped(group_path: str, resource: str, namespace: str | None) -> str:
        if namespace is None:
            return f"{group_path}/{resource}"
        return f"{group_path}/namespaces/{quote(namespace, safe='')}/{resource}"

    def list_nodes(self) -> list[models.Node]:
        return self._list("/api/v1/nodes", models.node_from_api)

    def machine_ids(self) -> dict[str, str]:
        """Node name → the machine id its kubelet reported."""
        return dict(self._list("/api/v1/nodes", lambda n: (n["metadata"]["name"], ((n.get("status") or {}).get("nodeInfo") or {}).get("machineID", ""))))

    def list_pods(self, namespace: str | None = None) -> list[models.Pod]:
        return self._list(self._scoped("/api/v1", "pods", namespace), models.pod_from_api)

    def list_services(self, namespace: str | None = None) -> list[models.Service]:
        return self._list(self._scoped("/api/v1", "services", namespace), models.service_from_api)

    def list_deployments(self, namespace: str | None = None) -> list[models.Deployment]:
        return self._list(self._scoped("/apis/apps/v1", "deployments", namespace), models.deployment_from_api)

    def list_replicasets(self, namespace: str | None = None) -> list[models.ReplicaSet]:
        return self._list(self._scoped("/apis/apps/v1", "replicasets", namespace), models.replicaset_from_api)

    def _optional(self, path: str, parse: Callable[[dict], T]) -> list[T] | None:
        """A read the credential may lack (a connection made before it was granted) or the cluster may not
        serve: ``None`` means not read, never an empty list."""
        try:
            return self._list(path, parse)
        except IntegrationError as error:
            if error.code is ErrorCode.CLUSTER_FORBIDDEN or "HTTP 404" in error.message:
                return None
            raise

    def list_autoscalers(self, namespace: str) -> list[models.Autoscaler] | None:
        return self._optional(self._scoped("/apis/autoscaling/v2", "horizontalpodautoscalers", namespace), models.autoscaler_from_api)

    def list_disruption_budgets(self, namespace: str) -> list[models.DisruptionBudget] | None:
        return self._optional(self._scoped("/apis/policy/v1", "poddisruptionbudgets", namespace), models.disruption_budget_from_api)

    def list_quotas(self, namespace: str) -> list[models.Quota] | None:
        return self._optional(self._scoped("/api/v1", "resourcequotas", namespace), models.quota_from_api)

    def list_claims(self, namespace: str) -> list[models.Claim] | None:
        return self._optional(self._scoped("/api/v1", "persistentvolumeclaims", namespace), models.claim_from_api)

    def node_usage(self) -> list[models.Usage]:
        """From the Metrics API (metrics-server); fails when it is not installed or not ready."""
        return self._list("/apis/metrics.k8s.io/v1beta1/nodes", models.node_usage_from_api)

    def pod_usage(self, namespace: str) -> list[models.Usage]:
        return self._list(self._scoped("/apis/metrics.k8s.io/v1beta1", "pods", namespace), models.pod_usage_from_api)

    def proxy_get(self, namespace: str, service: str, port: int, path: str, headers: dict[str, str] | None = None,
                  *, answer_within: float | None = None) -> int:
        """Send one GET to a Service through the API server's proxy and return the application's HTTP status.

        The body is not read. ``path`` must already be checked by the caller (absolute, no ``..``). A 401 or
        403 may come from the API server (credential, RBAC) or from the application; both are returned as is.
        With ``answer_within`` (seconds), an application silent for that long gives 0 instead of an error.
        """
        target = f"/api/v1/namespaces/{quote(namespace, safe='')}/services/{quote(service, safe='')}:{int(port)}/proxy"
        try:
            with self._http.stream("GET", target + quote(path, safe="/?=&%-._~"), headers=headers,
                                   extensions=self._extensions, **({"timeout": answer_within} if answer_within else {})) as response:
                status = response.status_code
        except (httpx.TransportError, ssl.SSLError, OSError) as error:
            if answer_within and isinstance(error, httpx.ReadTimeout):
                return 0
            raise IntegrationError(
                ErrorCode.CLUSTER_UNREACHABLE, f"the cluster cannot be reached ({type(error).__name__})"
            ) from None
        return status

    def proxy_fetch(self, namespace: str, service: str, port: int, path: str,
                    headers: dict[str, str] | None = None) -> tuple[int, str, str]:
        """Like ``proxy_get``, and also the content type and up to ``MAX_PAGE_BYTES`` of the body as text."""
        target = f"/api/v1/namespaces/{quote(namespace, safe='')}/services/{quote(service, safe='')}:{int(port)}/proxy"
        try:
            with self._http.stream("GET", target + quote(path, safe="/?=&%-._~"), headers=headers,
                                   extensions=self._extensions) as response:
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) >= MAX_PAGE_BYTES:
                        break
                return (response.status_code, response.headers.get("content-type", ""),
                        bytes(body[:MAX_PAGE_BYTES]).decode("utf-8", "replace"))
        except (httpx.TransportError, ssl.SSLError, OSError) as error:
            raise IntegrationError(
                ErrorCode.CLUSTER_UNREACHABLE, f"the cluster cannot be reached ({type(error).__name__})"
            ) from None

    def cluster_uid(self) -> str:
        """The ``kube-system`` namespace UID: stable for the life of a cluster and different between clusters."""
        uid = (self._get(KUBE_SYSTEM_PATH).get("metadata") or {}).get("uid")
        if not uid:
            raise IntegrationError(ErrorCode.CLUSTER_API_ERROR, "the cluster did not report its identity")
        return str(uid)

    def missing_permissions(self) -> list[str]:
        """Names of the required reads the credential is refused. Other failures are raised."""
        missing = []
        checks = [*REQUIRED_READS, ("namespace kube-system", KUBE_SYSTEM_PATH)]
        for name, path in checks:
            try:
                self._get(path, {"limit": 1} if path != KUBE_SYSTEM_PATH else None)
            except IntegrationError as error:
                if error.code is not ErrorCode.CLUSTER_FORBIDDEN:
                    raise
                missing.append(name)
        return missing


def open_client(settings: Settings, *, transport: httpx.BaseTransport | None = None) -> KubernetesClient:
    """A client for the configured kubeconfig, with the loopback host replaced when running in a container."""
    connection = kubeconfig.load(settings.kubeconfig)
    if settings.kube_loopback_host:
        connection = kubeconfig.replace_loopback(connection, settings.kube_loopback_host)
    return KubernetesClient(connection, settings.request_timeout, transport=transport)

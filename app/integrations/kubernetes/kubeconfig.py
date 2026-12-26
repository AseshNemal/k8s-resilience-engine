"""Load the current context of one kubeconfig file into a ``Connection``.

TLS is always verified. Options that would weaken that, send the credential elsewhere or run a program
named in the file are refused: ``insecure-skip-tls-verify``, ``proxy-url``, basic authentication and
credential plugins (``exec``, ``auth-provider``).
"""

import base64
import binascii
import os
from dataclasses import dataclass, field, replace
from urllib.parse import urlsplit, urlunsplit

import yaml

from app.integrations.status import ErrorCode, IntegrationError

MAX_KUBECONFIG_BYTES = 1024 * 1024
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


@dataclass(frozen=True)
class Connection:
    server: str
    tls_server_name: str | None = None
    ca_data: bytes | None = None
    cert_data: bytes | None = field(default=None, repr=False)
    key_data: bytes | None = field(default=None, repr=False)
    token: str | None = field(default=None, repr=False)


def _invalid(message: str) -> IntegrationError:
    return IntegrationError(ErrorCode.KUBECONFIG_INVALID, message)


def _named(entries: object, name: object, key: str) -> dict | None:
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and entry.get("name") == name:
            body = entry.get(key)
            return body if isinstance(body, dict) else {}
    return None


def _read_bytes(entry: dict, data_key: str | None, file_key: str, base: str, what: str) -> bytes | None:
    """Embedded base64 takes precedence over a file path, as in kubectl."""
    if data_key and entry.get(data_key):
        try:
            return base64.b64decode(str(entry[data_key]), validate=True)
        except (binascii.Error, ValueError):
            raise _invalid(f"the {what} is not valid base64") from None
    if entry.get(file_key):
        path = os.path.join(base, os.path.expanduser(str(entry[file_key])))
        try:
            with open(path, "rb") as handle:
                return handle.read()
        except OSError:
            raise _invalid(f"the {what} file cannot be read") from None
    return None


def parse(document: object, base: str) -> Connection:
    """The connection of the document's current context. Relative paths resolve against ``base``."""
    if not isinstance(document, dict):
        raise _invalid("the file is not a kubeconfig")
    context = _named(document.get("contexts"), document.get("current-context"), "context")
    if not context:
        raise _invalid("the kubeconfig has no current context")
    cluster = _named(document.get("clusters"), context.get("cluster"), "cluster")
    if cluster is None:
        raise _invalid("the current context names a cluster that is not defined")
    user = _named(document.get("users"), context.get("user"), "user") if context.get("user") else {}
    if user is None:
        raise _invalid("the current context names a user that is not defined")

    server = cluster.get("server")
    parts = urlsplit(server) if isinstance(server, str) else None
    if not parts or parts.scheme != "https" or not parts.hostname:
        raise _invalid("the cluster has no https API server address")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise _invalid("the API server address must not contain credentials, a query or a fragment")
    if cluster.get("insecure-skip-tls-verify"):
        raise _invalid("insecure-skip-tls-verify is not supported: TLS is always verified")
    if cluster.get("proxy-url"):
        raise _invalid("proxy-url is not supported")
    if user.get("exec") is not None or user.get("auth-provider") is not None:
        raise _invalid("credential plugins (exec, auth-provider) are not supported and are never run")
    if user.get("username") or user.get("password"):
        raise _invalid("basic authentication is not supported")

    token = user.get("token")
    if not token and user.get("tokenFile"):
        token = (_read_bytes(user, None, "tokenFile", base, "token") or b"").decode("utf-8").strip()

    return Connection(
        server=server.rstrip("/"),
        tls_server_name=str(cluster["tls-server-name"]) if cluster.get("tls-server-name") else None,
        ca_data=_read_bytes(cluster, "certificate-authority-data", "certificate-authority", base, "certificate authority"),
        cert_data=_read_bytes(user, "client-certificate-data", "client-certificate", base, "client certificate"),
        key_data=_read_bytes(user, "client-key-data", "client-key", base, "client key"),
        token=str(token) if token else None,
    )


def _document(path: str) -> object:
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_KUBECONFIG_BYTES + 1)
    except FileNotFoundError:
        raise IntegrationError(ErrorCode.KUBECONFIG_MISSING, "no kubeconfig file is available") from None
    except OSError:
        raise _invalid("the kubeconfig file cannot be read") from None
    if len(data) > MAX_KUBECONFIG_BYTES:
        raise _invalid("the kubeconfig file is too large")
    try:
        return yaml.safe_load(data)
    except yaml.YAMLError:
        raise _invalid("the kubeconfig file is not valid YAML") from None


def load(path: str) -> Connection:
    return parse(_document(path), os.path.dirname(os.path.abspath(path)))


def current_context(path: str) -> str | None:
    """The name of the cluster entry in use; ``None`` when no kubeconfig names one."""
    try:
        document = _document(path)
    except IntegrationError:
        return None
    name = document.get("current-context") if isinstance(document, dict) else None
    return str(name) if name else None


def replace_loopback(connection: Connection, host: str) -> Connection:
    """Point a loopback API server address at ``host``, for a backend running in a container.

    The certificate is still checked against the original name, which local clusters (kind, Docker
    Desktop) issue for ``localhost`` and ``127.0.0.1``.
    """
    parts = urlsplit(connection.server)
    if parts.hostname not in LOOPBACK_HOSTS:
        return connection
    netloc = f"{host}:{parts.port}" if parts.port else host
    return replace(
        connection,
        server=urlunsplit(parts._replace(netloc=netloc)),
        tls_server_name=connection.tls_server_name or "localhost",
    )

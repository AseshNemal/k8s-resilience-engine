"""Saving the kubeconfig the host helper made for the backend's own account.

It is checked with the same rules as any kubeconfig the backend reads (TLS verified, no plugins, no
proxy), and must carry everything inline: a path in it would name a file inside this container.
"""

import os
import tempfile

import yaml

from extension_v2.integrations.kubernetes import kubeconfig
from extension_v2.integrations.status import ErrorCode, IntegrationError

FILE_KEYS = {"certificate-authority", "client-certificate", "client-key", "tokenFile"}


def _invalid(message: str) -> IntegrationError:
    return IntegrationError(ErrorCode.KUBECONFIG_INVALID, message)


def _file_keys(document: dict) -> set[str]:
    found = set()
    for section, key in (("clusters", "cluster"), ("users", "user")):
        for entry in document.get(section) or []:
            body = entry.get(key) if isinstance(entry, dict) else None
            if isinstance(body, dict):
                found |= FILE_KEYS & body.keys()
    return found


def save(text: str, path: str) -> None:
    """Check ``text`` and write it to ``path``, readable by this user only. Raises ``IntegrationError``."""
    if not isinstance(text, str) or not text.strip():
        raise _invalid("no kubeconfig was sent")
    if len(text.encode()) > kubeconfig.MAX_KUBECONFIG_BYTES:
        raise _invalid("the kubeconfig is too large")
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError:
        raise _invalid("the kubeconfig is not valid YAML") from None
    if not isinstance(document, dict):
        raise _invalid("the text is not a kubeconfig")
    if paths := _file_keys(document):
        raise _invalid(f"the kubeconfig refers to files ({', '.join(sorted(paths))}); everything must be inline")
    connection = kubeconfig.parse(document, "/")
    if not connection.token:
        raise _invalid("the kubeconfig has no token for the backend's account")

    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    # Written to a temporary file and renamed, so a reader never sees half a file.
    handle, temporary = tempfile.mkstemp(dir=directory, prefix=".kubeconfig-")
    try:
        with os.fdopen(handle, "w") as out:
            out.write(text)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise

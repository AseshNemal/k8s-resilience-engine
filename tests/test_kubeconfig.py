import base64

import pytest

from extension_v2.integrations.kubernetes.kubeconfig import parse, replace_loopback
from extension_v2.integrations.status import ErrorCode, IntegrationError


def kubeconfig(cluster: dict | None = None, user: dict | None = None) -> dict:
    return {
        "current-context": "dev",
        "contexts": [{"name": "dev", "context": {"cluster": "c", "user": "u"}}],
        "clusters": [{"name": "c", "cluster": {"server": "https://127.0.0.1:6443", **(cluster or {})}}],
        "users": [{"name": "u", "user": user if user is not None else {"token": "secret"}}],
    }


def test_reads_the_current_context():
    ca = base64.b64encode(b"ca-bytes").decode()
    connection = parse(kubeconfig({"certificate-authority-data": ca}), "/")
    assert connection.server == "https://127.0.0.1:6443"
    assert connection.ca_data == b"ca-bytes"
    assert connection.token == "secret"
    assert "secret" not in repr(connection)


@pytest.mark.parametrize(
    "cluster, user",
    [
        ({"insecure-skip-tls-verify": True}, None),
        ({"proxy-url": "http://proxy:3128"}, None),
        ({"server": "http://127.0.0.1:6443"}, None),
        (None, {"exec": {"command": "aws"}}),
        (None, {"auth-provider": {"name": "gcp"}}),
        (None, {"username": "admin", "password": "admin"}),
    ],
)
def test_refuses_unsafe_options(cluster, user):
    with pytest.raises(IntegrationError) as caught:
        parse(kubeconfig(cluster, user), "/")
    assert caught.value.code is ErrorCode.KUBECONFIG_INVALID


def test_loopback_is_replaced_and_the_certificate_name_kept():
    connection = replace_loopback(parse(kubeconfig(), "/"), "host.docker.internal")
    assert connection.server == "https://host.docker.internal:6443"
    assert connection.tls_server_name == "localhost"

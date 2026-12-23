import os
import stat

import pytest
import yaml

from extension_v2.connect.credential import save
from extension_v2.integrations.status import IntegrationError


def kubeconfig(cluster: dict | None = None, user: dict | None = None) -> str:
    return yaml.safe_dump({
        "current-context": "dev",
        "contexts": [{"name": "dev", "context": {"cluster": "c", "user": "u"}}],
        "clusters": [{"name": "c", "cluster": {"server": "https://127.0.0.1:6443", **(cluster or {})}}],
        "users": [{"name": "u", "user": user if user is not None else {"token": "account-token"}}],
    })


def test_saves_a_private_file(tmp_path):
    path = tmp_path / "kube" / "config"
    save(kubeconfig(), str(path))
    assert yaml.safe_load(path.read_text())["users"][0]["user"]["token"] == "account-token"
    if os.name != "nt":  # Windows has no Unix modes; the backend itself always runs in a Linux container
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


@pytest.mark.parametrize(
    "cluster, user",
    [
        ({"certificate-authority": "/etc/passwd"}, None),  # a path would read a file inside the container
        (None, {"tokenFile": "/var/run/secrets/token"}),
        ({"insecure-skip-tls-verify": True}, None),
        (None, {"exec": {"command": "sh"}}),
        (None, {}),  # no token for the account
    ],
)
def test_refuses_and_writes_nothing(tmp_path, cluster, user):
    path = tmp_path / "config"
    with pytest.raises(IntegrationError):
        save(kubeconfig(cluster, user), str(path))
    assert not path.exists()

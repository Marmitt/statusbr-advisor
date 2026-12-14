"""A short-lived kubeconfig for the assistant's read-only identity.

The harness (the admin side) issues the token. The collector only ever gets
the path of this file. The token never appears on a command line, where any
process on the Mac could read it, and the file is deleted when the run ends.

A token issued this way cannot be revoked on its own: it works until it
expires. So it lasts 10 minutes, the shortest the API server allows; a
collection takes about a minute.
"""

import json
import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from harness.live import Refused, Shell, kubectl

NAMESPACE = "oncall"
SERVICE_ACCOUNT = "oncall-reader"
CONTEXT = "oncall-reader"
MINUTES = 10
LOCAL_SERVER = re.compile(r"^https://(127\.0\.0\.1|localhost):[0-9]+$")
JWT = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")


def _cluster_field(shell: Shell, field: str) -> str:
    jsonpath = "jsonpath={.clusters[0].cluster." + field + "}"
    # --raw is needed for the CA data; the jsonpath prints only that field,
    # never the admin's client key.
    return shell.run(kubectl("config", "view", "--minify", "--raw", "-o", jsonpath))


def build(server: str, ca_data: str, token: str) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [
            {
                "name": "statusbr",
                "cluster": {"server": server, "certificate-authority-data": ca_data},
            }
        ],
        "users": [{"name": SERVICE_ACCOUNT, "user": {"token": token}}],
        "contexts": [
            {
                "name": CONTEXT,
                "context": {"cluster": "statusbr", "user": SERVICE_ACCOUNT},
            }
        ],
        "current-context": CONTEXT,
    }


@contextmanager
def reader_kubeconfig(shell: Shell | None = None) -> Iterator[Path]:
    """Yield the path of a 10-minute reader kubeconfig; delete it afterwards."""
    shell = shell or Shell()
    server = _cluster_field(shell, "server").strip()
    if not LOCAL_SERVER.match(server):
        raise Refused(f"the cluster's API is at {server}, not on this Mac")
    ca_data = _cluster_field(shell, "certificate-authority-data").strip()
    token = shell.run(
        kubectl(
            "-n", NAMESPACE, "create", "token", SERVICE_ACCOUNT,
            f"--duration={MINUTES}m",
        )
    ).strip()  # fmt: skip
    if not JWT.match(token):
        raise Refused("kubectl did not return a token")

    folder = Path(tempfile.mkdtemp(prefix="oncall-reader-"))  # only you: 0700
    try:
        path = folder / "kubeconfig.json"
        # Created readable and writable by you only, before anything is written.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(build(server, ca_data, token), f)
        yield path
    finally:
        shutil.rmtree(folder, ignore_errors=True)

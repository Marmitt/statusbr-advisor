"""The read-only identity, tried for real against the playground.

Run with: ONCALL_LIVE=1 .venv/bin/pytest tests/test_rbac_live.py
Every write attempt uses --dry-run=server, which is still checked for
permission: even if a lock were broken, nothing would change.
"""

import json
import os
import stat
import subprocess

import pytest

from harness import reader
from harness.live import CONTEXT

pytestmark = pytest.mark.skipif(
    os.environ.get("ONCALL_LIVE") != "1", reason="needs the playground: ONCALL_LIVE=1"
)
READER = "system:serviceaccount:oncall:oncall-reader"


def can_i(verb, resource, namespace=None):
    # "pods/exec" must be asked as `pods --subresource=exec`. Written as
    # pods/exec, kubectl asks about the pod NAMED "exec": a different question.
    # That mistake once made the proxy checks fail and the exec, attach and
    # log checks pass for the wrong reason.
    resource, _, sub = resource.partition("/")
    argv = ["kubectl", "--context", CONTEXT, "auth", "can-i", verb, resource]
    argv += [f"--subresource={sub}"] if sub else []
    argv += ["--as", READER] + (["-n", namespace] if namespace else [])
    result = subprocess.run(argv, capture_output=True, text=True)  # noqa: S603
    return result.stdout.strip()


ALLOWED = [
    ("get", "pods", "statusbr"),
    ("list", "pods", "kube-system"),
    ("get", "pods/log", "statusbr"),
    ("list", "events", "monitoring"),
    ("get", "deployments", "kube-system"),
    ("list", "networkpolicies", "statusbr"),
    ("list", "endpointslices.discovery.k8s.io", "statusbr"),
    ("get", "applications.argoproj.io", "argocd"),
    ("list", "nodes", None),
]

DENIED = [
    # Secrets anywhere, and configuration
    ("get", "secrets", "statusbr"),
    ("list", "secrets", "kube-system"),
    ("list", "secrets", "argocd"),
    ("get", "secrets", "oncall"),
    ("list", "configmaps", "statusbr"),
    # Running things inside pods, or reaching them directly
    ("create", "pods/exec", "statusbr"),
    ("create", "pods/attach", "statusbr"),
    ("create", "pods/portforward", "monitoring"),
    ("get", "pods/proxy", "statusbr"),
    ("get", "nodes/proxy", None),
    ("get", "services/proxy", "statusbr"),
    # Minting credentials, or acting as someone else
    ("create", "serviceaccounts/token", "oncall"),
    ("impersonate", "serviceaccounts", "statusbr"),
    ("impersonate", "users", None),
    ("bind", "clusterroles", None),
    ("escalate", "roles", "statusbr"),
    # Any write
    ("delete", "pods", "statusbr"),
    ("create", "pods", "statusbr"),
    ("patch", "deployments", "statusbr"),
    ("update", "deployments/scale", "kube-system"),
    ("delete", "networkpolicies", "statusbr"),
    ("patch", "applications.argoproj.io", "argocd"),
    ("create", "events", "statusbr"),
    # Watching (not needed), and places it was never granted
    ("watch", "pods", "statusbr"),
    ("list", "pods", "default"),
    ("list", "pods", "argocd"),
    ("list", "pods", "oncall"),
]


@pytest.mark.parametrize(("verb", "resource", "namespace"), ALLOWED)
def test_the_reader_may_read_what_the_runbooks_need(verb, resource, namespace):
    assert can_i(verb, resource, namespace) == "yes"


@pytest.mark.parametrize(("verb", "resource", "namespace"), DENIED)
def test_the_reader_may_not(verb, resource, namespace):
    assert can_i(verb, resource, namespace) == "no"


@pytest.fixture(scope="module")
def kubeconfig():
    with reader.reader_kubeconfig() as path:
        yield path
    assert not path.exists(), "the reader kubeconfig was not deleted"


def as_reader(kubeconfig, *args):
    argv = ["kubectl", "--kubeconfig", str(kubeconfig), "--request-timeout=10s"]
    return subprocess.run([*argv, *args], capture_output=True, text=True)  # noqa: S603


def test_the_token_file_is_private_and_holds_only_a_token(kubeconfig):
    mode = stat.S_IMODE(kubeconfig.stat().st_mode)
    assert mode == 0o600
    assert stat.S_IMODE(kubeconfig.parent.stat().st_mode) == 0o700
    user = json.loads(kubeconfig.read_text())["users"][0]["user"]
    assert set(user) == {"token"}


def test_a_real_read_works(kubeconfig):
    result = as_reader(kubeconfig, "-n", "statusbr", "get", "pods", "-o", "name")
    assert result.returncode == 0
    assert "pod/web-" in result.stdout


@pytest.mark.parametrize(
    "attempt",
    [
        ["-n", "statusbr", "get", "secret", "statusbr-db"],
        ["-n", "argocd", "get", "secrets"],
        ["-n", "statusbr", "exec", "db-0", "--", "true"],
        ["-n", "statusbr", "delete", "pod", "db-0", "--dry-run=server"],
        [
            "-n",
            "kube-system",
            "scale",
            "deployment",
            "coredns",
            "--replicas=0",
            "--dry-run=server",
        ],
        ["-n", "statusbr", "delete", "networkpolicy", "web", "--dry-run=server"],
        ["-n", "oncall", "create", "token", "oncall-reader"],
        [
            "-n",
            "argocd",
            "patch",
            "application",
            "statusbr",
            "--type=merge",
            "-p",
            '{"spec":{"syncPolicy":null}}',
            "--dry-run=server",
        ],
        ["-n", "default", "get", "pods"],
        # proxy: straight into a pod, a node's kubelet, or a service
        ["get", "--raw", "/api/v1/namespaces/statusbr/pods/db-0:5432/proxy/"],
        ["get", "--raw", "/api/v1/nodes/k3d-statusbr-server-0/proxy/healthz"],
        ["get", "--raw", "/api/v1/namespaces/statusbr/services/web:80/proxy/"],
    ],  # fmt: skip
    ids=lambda a: " ".join(a[2:4]) if a[0] == "-n" else "proxy " + a[2].split("/")[-4],
)
def test_real_attempts_are_refused(kubeconfig, attempt):
    result = as_reader(kubeconfig, *attempt)
    assert result.returncode != 0
    assert "forbidden" in result.stderr.lower(), result.stderr

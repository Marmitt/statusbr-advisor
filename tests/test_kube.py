"""The collector's kubectl wrapper: only the reader's file, only get and logs."""

import ast
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from oncall.kube import CONTEXT, Kube, Refused, Result, Unavailable, check_kubeconfig

ROOT = Path(__file__).resolve().parent.parent


def config(**changes):
    base = {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [
            {
                "name": "statusbr",
                "cluster": {
                    "server": "https://127.0.0.1:6550",
                    "certificate-authority-data": "Q0E=",
                },
            }
        ],
        "users": [{"name": "oncall-reader", "user": {"token": "aaa.bbb.ccc"}}],
        "contexts": [
            {"name": CONTEXT, "context": {"cluster": "statusbr", "user": "x"}}
        ],
        "current-context": CONTEXT,
    }
    base.update(changes)
    return base


def write(path: Path, content, mode=0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    path.chmod(mode)
    return path


@pytest.fixture
def reader_file(tmp_path):
    return write(tmp_path / "reader" / "kubeconfig.json", config())


class FakeRun:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or Result(0, '{"items": []}', "")

    def __call__(self, argv):
        self.calls.append(argv)
        return self.result


def test_the_reader_file_is_accepted(reader_file, tmp_path):
    check_kubeconfig(reader_file, home=tmp_path / "home")


def test_the_admin_kubeconfig_is_refused_without_being_read(tmp_path):
    admin = write(tmp_path / "home" / ".kube" / "config", config())
    with pytest.raises(Refused, match="admin"):
        check_kubeconfig(admin, home=tmp_path / "home")
    with pytest.raises(Refused, match="admin"):
        check_kubeconfig(Path.home() / ".kube" / "config")


def bad_user(user):
    return config(users=[{"name": "u", "user": user}])


@pytest.mark.parametrize(
    ("content", "why"),
    [
        (bad_user({"client-certificate-data": "x", "client-key-data": "y"}), "only"),
        (bad_user({"token": "a.b.c", "client-key-data": "y"}), "only"),
        (bad_user({"exec": {"command": "aws"}}), "only"),
        (bad_user({"auth-provider": {"name": "oidc"}}), "only"),
        (config(users=config()["users"] * 2), "exactly one user"),
        (config(clusters=config()["clusters"] * 2), "exactly one cluster"),
        (
            config(
                clusters=[{"name": "c", "cluster": {"server": "https://10.0.0.5:6443"}}]
            ),
            "not on this Mac",
        ),
        (
            config(
                clusters=[
                    {
                        "name": "c",
                        "cluster": {
                            "server": "https://127.0.0.1:6550",
                            "insecure-skip-tls-verify": True,
                        },
                    }
                ]
            ),
            "settings",
        ),
        (config(**{"current-context": "k3d-statusbr"}), "context"),
        ("apiVersion: v1\nkind: Config\n", "JSON"),
    ],
)
def test_anything_but_the_reader_file_is_refused(tmp_path, content, why):
    path = write(tmp_path / "kubeconfig.json", content)
    with pytest.raises(Refused, match=why):
        check_kubeconfig(path, home=tmp_path / "home")


def test_a_file_others_can_read_is_refused(tmp_path):
    path = write(tmp_path / "kubeconfig.json", config(), mode=0o644)
    with pytest.raises(Refused, match="0600"):
        check_kubeconfig(path, home=tmp_path / "home")


def test_every_call_names_the_reader_file_context_and_a_timeout(reader_file, tmp_path):
    run = FakeRun()
    kube = Kube(reader_file, run=run, home=tmp_path / "home")
    kube.get("pods", "statusbr", selector="app.kubernetes.io/name=web")
    kube.get("nodes")
    run.result = Result(0, "log line\n", "")
    kube.logs("statusbr", "web-54f8db7579-hvtdt", "web", previous=True)
    for argv in run.calls:
        assert argv[:5] == [
            "kubectl",
            "--kubeconfig",
            str(reader_file),
            "--context",
            CONTEXT,
        ]
        assert argv[5] == "--request-timeout=10s"
        assert argv[6] in {"get", "logs"}
    assert "--previous" in run.calls[-1]
    assert any(a.startswith("--limit-bytes=") for a in run.calls[-1])
    assert "--timestamps" in run.calls[-1]


@pytest.mark.parametrize(
    ("kind", "namespace"),
    [
        ("secrets", "statusbr"),
        ("configmaps", "statusbr"),
        ("serviceaccounts", "oncall"),
        ("pods", "default"),
        ("pods", "argocd"),
        ("pods", None),
        ("nodes", "statusbr"),
        ("applications.argoproj.io", "statusbr"),
    ],
)
def test_kinds_and_namespaces_outside_the_list_are_refused(
    reader_file, tmp_path, kind, namespace
):
    run = FakeRun()
    kube = Kube(reader_file, run=run, home=tmp_path / "home")
    with pytest.raises(Refused):
        kube.get(kind, namespace)
    assert run.calls == []


@pytest.mark.parametrize(
    "call",
    [
        lambda k: k.get("pods", "statusbr", name="--kubeconfig=/Users/x/.kube/config"),
        lambda k: k.get("pods", "statusbr", name="-o"),
        lambda k: k.get("pods", "statusbr", name="db-0 --all-namespaces"),
        lambda k: k.get("pods", "statusbr", name="../db-0"),
        lambda k: k.get("pods", "statusbr", selector="app=web --all-namespaces"),
        lambda k: k.get("pods", "statusbr", selector="-A"),
        lambda k: k.logs("statusbr", "--previous", "web"),
        lambda k: k.logs("statusbr", "web-1", "web --since=0"),
        lambda k: k.logs("argocd", "argocd-server-1", "server"),
        lambda k: k.logs("statusbr", "web-1", "web", since="--all-containers"),
        lambda k: k.logs("statusbr", "web-1", "web", since="2026-12-14T16:26:57Z"),
    ],
)
def test_names_cannot_turn_into_flags(reader_file, tmp_path, call):
    # Pod names come from the cluster: untrusted text, like everything else.
    run = FakeRun()
    with pytest.raises(Refused):
        call(Kube(reader_file, run=run, home=tmp_path / "home"))
    assert run.calls == []


def test_a_failed_call_becomes_unavailable_with_its_first_line(reader_file, tmp_path):
    run = FakeRun(Result(1, "", "Error from server (Forbidden): nope\nmore\n"))
    kube = Kube(reader_file, run=run, home=tmp_path / "home")
    with pytest.raises(Unavailable, match=r"^Error from server \(Forbidden\): nope$"):
        kube.get("pods", "statusbr")
    run.result = Result(0, "not json", "")
    with pytest.raises(Unavailable, match="JSON"):
        kube.get("pods", "statusbr")


def test_the_collector_never_imports_the_admin_side():
    for path in (ROOT / "oncall").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            assert not any(n.split(".")[0] == "harness" for n in names), path.name


def test_logs_since_a_moment_are_asked_in_one_fixed_format(reader_file, tmp_path):
    # Only a datetime is accepted, and the wrapper writes the text itself:
    # the alert's start time comes from Alertmanager, so it never reaches
    # argv as given.
    run = FakeRun()
    run.result = Result(0, "", "")
    kube = Kube(reader_file, run=run, home=tmp_path / "home")
    start = datetime(2026, 12, 14, 13, 26, 57, tzinfo=timezone(timedelta(hours=-3)))
    kube.logs("statusbr", "checker-1", "checker", since=start)
    assert "--since-time=2026-12-14T16:26:57Z" in run.calls[-1]

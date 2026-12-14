"""The collector's only way into the cluster: `kubectl get` and `kubectl logs`.

The real lock is the reader identity (deploy/rbac.yaml): even this code cannot
do more than it allows. These checks refuse earlier and say why, and they
make sure the collector can never run with the admin's kubeconfig.

Nothing here imports the harness, which holds the admin side.
"""

import json
import os
import re
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

CONTEXT = "oncall-reader"
LOCAL_SERVER = re.compile(r"^https://(127\.0\.0\.1|localhost):[0-9]+$")
NAMESPACES = ("statusbr", "monitoring", "kube-system")
# What the collector may ask for, and where: a copy of deploy/rbac.yaml.
KINDS: dict[str, tuple[str | None, ...]] = {
    "pods": NAMESPACES,
    "events": NAMESPACES,
    "services": NAMESPACES,
    "deployments": NAMESPACES,
    "statefulsets": NAMESPACES,
    "replicasets": NAMESPACES,
    "networkpolicies": NAMESPACES,
    "ingresses": NAMESPACES,
    "endpointslices": NAMESPACES,
    "applications.argoproj.io": ("argocd",),
    "nodes": (None,),
}
# Kubernetes names (RFC 1123), so a value can never start with "-" and be
# read as a flag. Selectors: key=value pairs of the same characters.
NAME = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")
SELECTOR = re.compile(
    r"^[a-z0-9./_-]+=[a-zA-Z0-9._-]+(,[a-z0-9./_-]+=[a-zA-Z0-9._-]+)*$"
)
TIMEOUT = "--request-timeout=10s"
LOG_BYTES = 1_000_000  # read at most this much of one log; the bundle keeps less


class Refused(Exception):
    """The collector will not do this."""


class Unavailable(Exception):
    """The cluster did not answer; the bundle lists it as missing."""


def check_kubeconfig(path: Path, home: Path | None = None) -> None:
    """Accept only a reader kubeconfig: one token, one local cluster."""
    home = home or Path.home()
    path = path.resolve()
    if path.is_relative_to((home / ".kube").resolve()):
        raise Refused("that is the admin's kubeconfig folder; use the reader's")
    info = path.stat()
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise Refused(f"{path} can be read by other users; it must be 0600")
    if info.st_uid != os.getuid():
        raise Refused(f"{path} belongs to another user")
    try:
        config = json.loads(path.read_text())
    except (ValueError, UnicodeDecodeError) as e:
        raise Refused("the reader kubeconfig is JSON; this is not") from e

    users, clusters = config.get("users", []), config.get("clusters", [])
    if len(users) != 1 or set(users[0].get("user", {})) != {"token"}:
        # No client certificate, no key, no exec or auth-provider plugin:
        # anything but a plain token means this is not the reader's file.
        raise Refused("the kubeconfig must hold exactly one user with only a token")
    if len(clusters) != 1:
        raise Refused("the kubeconfig must hold exactly one cluster")
    cluster = clusters[0].get("cluster", {})
    if set(cluster) - {"server", "certificate-authority-data"}:
        raise Refused("the cluster entry has settings the reader's never has")
    if not LOCAL_SERVER.match(cluster.get("server", "")):
        raise Refused("the cluster is not on this Mac")
    if config.get("current-context") != CONTEXT:
        raise Refused(f"the kubeconfig's context is not {CONTEXT}")


@dataclass
class Result:
    returncode: int
    stdout: str
    stderr: str


def _run(argv: list[str]) -> Result:
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}
    try:
        done = subprocess.run(  # noqa: S603  (a list, never a shell string)
            argv, capture_output=True, text=True, env=env, timeout=30
        )
    except subprocess.TimeoutExpired:
        return Result(124, "", "kubectl did not finish in 30 s")
    return Result(done.returncode, done.stdout, done.stderr)


class Kube:
    def __init__(
        self,
        kubeconfig: Path,
        run: Callable[[list[str]], Result] = _run,
        home: Path | None = None,
    ):
        check_kubeconfig(kubeconfig, home)
        self.kubeconfig = kubeconfig
        self._run = run

    def _kubectl(self, *args: str) -> str:
        argv = ["kubectl", "--kubeconfig", str(self.kubeconfig), "--context", CONTEXT]
        result = self._run([*argv, TIMEOUT, *args])
        if result.returncode:
            first = (result.stderr.strip().splitlines() or ["no error message"])[0]
            raise Unavailable(first[:300])
        return result.stdout

    def get(
        self,
        kind: str,
        namespace: str | None = None,
        *,
        name: str | None = None,
        selector: str | None = None,
    ) -> dict:
        if kind not in KINDS:
            raise Refused(f"the collector does not read {kind}")
        if namespace not in KINDS[kind]:
            raise Refused(f"the collector does not read {kind} in {namespace}")
        args = ["get", kind]
        if name is not None:
            args.append(_checked(NAME, name))
        if namespace:
            args += ["-n", namespace]
        if selector is not None:
            args += ["-l", _checked(SELECTOR, selector)]
        out = self._kubectl(*args, "-o", "json")
        try:
            return json.loads(out)
        except ValueError as e:
            raise Unavailable("kubectl did not return JSON") from e

    def logs(
        self,
        namespace: str,
        pod: str,
        container: str,
        *,
        previous: bool = False,
        tail: int = 100,
        since: datetime | None = None,
    ) -> str:
        if namespace not in NAMESPACES:
            raise Refused(f"the collector does not read logs in {namespace}")
        args = [
            "logs", _checked(NAME, pod), "-c", _checked(NAME, container),
            "-n", namespace, f"--tail={int(tail)}", f"--limit-bytes={LOG_BYTES}",
            "--timestamps",  # the runtime's time: uvicorn's lines carry none
        ]  # fmt: skip
        if previous:
            args.append("--previous")
        if since is not None:
            # A datetime only, written here: no text from outside reaches argv.
            if not isinstance(since, datetime) or since.tzinfo is None:
                raise Refused("since must be a datetime with a time zone")
            args.append(f"--since-time={since.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}")
        return self._kubectl(*args)


def _checked(pattern: re.Pattern, value: str) -> str:
    if not pattern.match(value):
        raise Refused(f"not a valid Kubernetes name or selector: {value[:60]!r}")
    return value

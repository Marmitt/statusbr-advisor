"""The admin side of one collection.

1. Bring the harness clone up to date (the git history the collector reads).
2. Mint the 10-minute reader kubeconfig.
3. Open the runbook's port-forward to Prometheus and Alertmanager, on
   127.0.0.1 only. The reader has no port-forward permission, so the admin
   opens it, for the length of the collection.
4. Run the collector as its own process, with the reader's file and no
   KUBECONFIG: it cannot fall back to the admin's credentials.
5. Close the port-forward and delete the reader's file, whatever happened.
"""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from harness import reader
from harness.live import Harness, Refused, Shell, kubectl

PORTS = (9090, 9093)
FORWARD = kubectl(
    "-n", "monitoring", "port-forward", "--address", "127.0.0.1",
    "pod/prometheus-0", *map(str, PORTS),
)  # fmt: skip
SAFE_ENV = ("PATH", "HOME", "LANG")


def listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def collect(
    alert: str,
    root: Path,
    shell: Shell | None = None,
    popen=subprocess.Popen,
    run=subprocess.run,
    ports=PORTS,
    env: dict | None = None,
) -> int:
    shell = shell or Shell()
    busy = [p for p in ports if listening(p)]
    if busy:
        # Something already answers there: maybe an old port-forward, maybe
        # not Prometheus at all. The collector must know what it talks to.
        raise Refused(f"port(s) {busy} already in use on this Mac; close it first")
    harness = Harness(root, shell)
    harness._prepare_clone()
    source = env if env is not None else os.environ
    child_env = {k: v for k, v in source.items() if k in SAFE_ENV}

    with reader.reader_kubeconfig(shell) as kubeconfig:
        print("  $", " ".join(FORWARD))
        forward = popen(FORWARD, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 15
            while not all(listening(p) for p in ports):
                if forward.poll() is not None or time.monotonic() > deadline:
                    raise Refused("the port-forward to prometheus-0 did not start")
                time.sleep(0.3)
            argv = [
                sys.executable, "-m", "oncall", "collect", alert,
                "--kubeconfig", str(kubeconfig), "--repo", str(harness.clone),
                "--out", str(root / "runs"),
            ]  # fmt: skip
            sys.stdout.flush()  # our lines first, then the collector's
            return run(argv, cwd=root, env=child_env).returncode  # noqa: S603
        finally:
            forward.terminate()
            try:
                forward.wait(timeout=5)
            except subprocess.TimeoutExpired:
                forward.kill()

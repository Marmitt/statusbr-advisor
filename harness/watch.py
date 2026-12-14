"""python3 -m harness wait ALERT... : wait until the alerts fire, print when.

Reads Alertmanager through its own port-forward on 127.0.0.1:19093, so the
collector's port-forward (9090, 9093) stays free. The times it prints are
Alertmanager's own `startsAt`, in UTC: the measured times the evaluation
publishes, not estimates.
"""

import json
import subprocess
import time
import urllib.request

from harness.live import Refused, kubectl

SIDE_PORT = 19093
URL = f"http://127.0.0.1:{SIDE_PORT}/api/v2/alerts"
FORWARD = kubectl(
    "-n", "monitoring", "port-forward", "--address", "127.0.0.1",
    "pod/prometheus-0", f"{SIDE_PORT}:9093",
)  # fmt: skip
POLL_SECONDS = 15


def firing(alerts: list[dict], names: set[str]) -> dict[str, str]:
    """The earliest startsAt of each wanted alert that is firing.
    Suppressed (inhibited) alerts count: they fired, a rule only hides them."""
    found: dict[str, str] = {}
    for a in alerts:
        name = (a.get("labels") or {}).get("alertname")
        state = (a.get("status") or {}).get("state")
        if name in names and state in ("active", "suppressed"):
            start = a.get("startsAt", "")
            found[name] = min(found.get(name, start), start)
    return found


def _fetch() -> list[dict]:
    with urllib.request.urlopen(URL, timeout=5) as response:  # noqa: S310 (fixed URL)
        return json.loads(response.read())


def wait(
    names: list[str],
    minutes: float,
    popen=subprocess.Popen,
    fetch=_fetch,
    clock=time.monotonic,
    sleep=time.sleep,
) -> dict[str, str]:
    wanted, seen = set(names), {}
    print("  $", " ".join(FORWARD), flush=True)
    forward = popen(FORWARD, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = clock() + minutes * 60
        while True:
            if forward.poll() is not None:
                raise Refused("the port-forward to Alertmanager stopped")
            try:
                now = firing(fetch(), wanted)
            except OSError:
                now = {}  # not up yet, or a blip: try again
            for name, start in sorted(now.items()):
                if name not in seen:
                    seen[name] = start
                    print(f"  firing: {name} since {start}", flush=True)
            if wanted <= set(seen) or clock() > deadline:
                break
            sleep(POLL_SECONDS)
    finally:
        forward.terminate()
        try:
            forward.wait(timeout=5)
        except subprocess.TimeoutExpired:
            forward.kill()
    for name in sorted(wanted - set(seen)):
        print(f"  not firing after {minutes:g} min: {name}", flush=True)
    return seen

"""python3 -m harness wait ALERT... : wait until the alerts fire, print when.

Reads Alertmanager through its own port-forward on 127.0.0.1:19093, so the
collector's port-forward (9090, 9093) stays free. The times it prints are
Alertmanager's own `startsAt`, in UTC: the measured times the evaluation
publishes, not estimates.
"""

import json
import subprocess
import time
import urllib.error
import urllib.request

from harness.live import PAGE, Refused, kubectl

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


def pods_ready(pods: dict) -> bool:
    """Every pod Running with every container ready (kubectl get pods -o json)."""
    for pod in pods.get("items", []):
        status = pod.get("status", {})
        if pod["metadata"].get("deletionTimestamp") or status.get("phase") != "Running":
            return False
        if not all(c.get("ready") for c in status.get("containerStatuses") or []):
            return False
    return True


def service_ok(app: dict, want: str, pods: dict, page_status: int) -> bool:
    """Argo CD on the wanted revision, Synced and Healthy; pods ready; page 200."""
    status = app.get("status", {})
    return (
        status.get("sync", {}).get("revision") == want
        and status.get("sync", {}).get("status") == "Synced"
        and status.get("health", {}).get("status") == "Healthy"
        and pods_ready(pods)
        and page_status == 200
    )


def _now() -> str:
    return time.strftime("%H:%M:%SZ", time.gmtime())


def _kube_json(*args: str) -> dict:
    done = subprocess.run(  # noqa: S603  (a fixed list, admin context, read only)
        kubectl(*args, "-o", "json"), capture_output=True, text=True, timeout=30
    )
    return json.loads(done.stdout) if done.returncode == 0 else {}


def _page_status() -> int:
    try:
        with urllib.request.urlopen(PAGE + "/", timeout=5) as response:  # noqa: S310
            return response.status
    except urllib.error.HTTPError as e:
        return e.code
    except OSError:
        return 0


def healthy(
    want: str,
    minutes: float,
    popen=subprocess.Popen,
    kube_json=_kube_json,
    page_status=_page_status,
    fetch=_fetch,
    clock=time.monotonic,
    sleep=time.sleep,
) -> dict:
    """Wait until the service is back, then until no alert is active.
    Returns the UTC time of each (None if it did not happen in time)."""
    times = {"service": None, "alerts_clear": None}
    print("  $", " ".join(FORWARD), flush=True)
    forward = popen(FORWARD, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = clock() + minutes * 60
        while clock() <= deadline:
            if not times["service"]:
                app = kube_json("-n", "argocd", "get", "application", "statusbr")
                pods = kube_json("-n", "statusbr", "get", "pods")
                if service_ok(app, want, pods, page_status()):
                    times["service"] = _now()
                    print(f"  service back at {times['service']}", flush=True)
            if times["service"]:
                try:
                    alerts = fetch()
                except OSError:
                    alerts = None  # not reachable: unknown, not "clear"
                if alerts is not None and not [
                    a
                    for a in alerts
                    if (a.get("status") or {}).get("state") == "active"
                ]:
                    times["alerts_clear"] = _now()
                    print(f"  no alert active at {times['alerts_clear']}", flush=True)
                    break
            sleep(POLL_SECONDS)
    finally:
        forward.terminate()
        try:
            forward.wait(timeout=5)
        except subprocess.TimeoutExpired:
            forward.kill()
    for name, when in times.items():
        if not when:
            print(f"  not reached after {minutes:g} min: {name}", flush=True)
    return times

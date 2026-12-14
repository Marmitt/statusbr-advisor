"""Option A for the official pass (the user's choice, 14 Dec 2026): each
bundle holds only its own incident.

The collector's window starts BEFORE_ALERT (30 min) before the alert, and an
alert always comes after its break. So a break at least QUIET after the
cluster was last healthy, or last started, keeps the previous incident out of
the window, whatever the alert's delay. A rule built on the delays measured
in the pilot would fail the first time Argo CD synced early.

Checked twice: `break --live` refuses too early (and when the quiet start is
unknown: fail closed), and after each collection the bundle's own window is
compared with it and the verdict saved next to the bundle (harness.json).
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from harness.live import Refused, Shell, kubectl
from oncall.collect import BEFORE_ALERT

QUIET = BEFORE_ALERT + timedelta(minutes=1)


def _state(root: Path) -> Path:
    return root / "runs" / "last-healthy.json"


def _parse(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def record_healthy(root: Path, at: datetime) -> None:
    path = _state(root)
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"at": at.astimezone(UTC).isoformat()}) + "\n")


def quiet_since(root: Path, shell: Shell) -> datetime:
    """The later of: when `harness healthy` last saw the cluster healthy, and
    when a node last became Ready (a started cluster restarts every pod, which
    is noise in the window too). A node that is not Ready now does not count:
    S15 kills one on purpose, after the break."""
    times = []
    if _state(root).exists():
        times.append(_parse(json.loads(_state(root).read_text())["at"]))
    nodes = json.loads(shell.run(kubectl("get", "nodes", "-o", "json")) or "{}")
    for node in nodes.get("items", []):
        for cond in node.get("status", {}).get("conditions", []):
            if cond.get("type") == "Ready" and cond.get("status") == "True":
                times.append(_parse(cond["lastTransitionTime"]))
    if not times:
        raise Refused("cannot tell when the cluster was last quiet")
    return max(times)


def check_break(root: Path, shell: Shell, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    since = quiet_since(root, shell)
    earliest = since + QUIET
    if now < earliest:
        wait = int((earliest - now).total_seconds() // 60) + 1
        raise Refused(
            f"the previous incident would still be in the evidence window: quiet "
            f"since {since:%H:%M:%S} UTC, so no break before {earliest:%H:%M:%S} "
            f"UTC (about {wait} min). Pilot work only: --allow-overlap"
        )


def window_report(
    root: Path, bundle_dir: Path, shell: Shell, scenario: str | None = None
) -> dict:
    bundle = json.loads((bundle_dir / "bundle.json").read_text())
    since = quiet_since(root, shell)
    report = {
        "scenario": scenario,  # the active one: its answer key scores this bundle
        "quiet_since": since.isoformat(),
        "evidence_since": bundle["evidence_since"],
        "window_clean": _parse(bundle["evidence_since"]) >= since,
    }
    (bundle_dir / "harness.json").write_text(json.dumps(report, indent=2) + "\n")
    return report

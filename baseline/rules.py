"""The runbooks' first steps as rules (statusbr-k8s, docs/runbooks.md).

Tried in this order; the first that applies decides.

DNS      ClusterDNSDown is the alert, or fires next to it. Its runbook expects
         StatusPageDown, TargetDown and ResultsStale "at the same time", so
         DNS comes first. "READY 0/0 means someone scaled it down": if CoreDNS
         wants 0 replicas, scale it back, as a command for a person (k3s
         manages CoreDNS, not Git). If it has replicas, there is nothing to
         restore: for the DNS alert itself no change; for another alert, go on.
NODE     NodeNotReady: "here a node is a container: is it running?". Name the
         node that is not Ready; starting its container is a command for a
         person, to run if `docker ps` shows it stopped.
CHANGE   "What changed? ... Most incidents in this project came from a change"
         and "Restore service first (usually git revert and push)": revert the
         commit made inside the evidence window (the 30 minutes before the
         alert), the newest if there are several.
NOTHING  No rule applies: no change, low confidence, and the first check.

The next check is always the alert's first read-only check from its runbook.
A name from the cluster goes into a command only if it is a plain Kubernetes
name (RFC 1123): alert labels are untrusted text.
"""

import re
from datetime import datetime

COMMIT = re.compile(
    r"^([0-9a-f]{7,40}) (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)) (.+)$"
)
COREDNS = re.compile(r"^Deployment coredns: wants (\d+)\b")
NODE_DOWN = re.compile(r"^(\S+): Ready=(?:False|Unknown)\b")
NAME = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
# "Every time", step 3: read the error itself.
ERROR = re.compile(
    r"refused|temporary failure|not known|timeout|timed out|oomkilled|backoff"
    r"|error|failed|can't|couldn't",
    re.IGNORECASE,
)
MAX_QUOTE = 200

# Each alert's first read-only check, from its runbook.
FIRST_CHECK = {
    "StatusPageDown": "kubectl -n statusbr logs deploy/web --tail=50",
    "ResultsStale": "kubectl -n statusbr get pods -l app.kubernetes.io/name=checker",
    "ClusterDNSDown": "kubectl -n kube-system get events --sort-by=.lastTimestamp",
    "NodeNotReady": "docker ps --filter name=k3d-statusbr",
    "ContainerOOMKilled": "kubectl -n {namespace} logs {pod} -c {container} --previous",
    "PodCannotStart": "kubectl -n {namespace} describe pod {pod}",
    "PodRestartingOften": "kubectl -n {namespace} logs {pod} -c {container} --previous",
    "TargetDown": "open http://localhost:9090/targets (after the port-forward)",
}
SCALE_DNS = "kubectl -n kube-system scale deployment coredns --replicas=1"


class _Labels(dict):
    """Label values for a command: plain names only, else a placeholder."""

    def __missing__(self, key):
        return f"<{key}>"


def decide(bundle: dict) -> tuple[str, dict]:
    """(rule, answer) for one bundle. The answer has the AI's shape."""
    alert = bundle["alert"]
    text = {s["title"]: s["text"] for s in bundle["sections"]}
    firing = text.get("Alerts firing now", "")
    check = FIRST_CHECK.get(alert, "kubectl -n statusbr get pods")
    check = check.format_map(_labels(bundle, alert))
    alert_line = _first(
        bundle, ("Alerts firing now",), lambda line: f"active {alert} " in line
    )
    evidence = [alert_line] if alert_line else []

    if alert == "ClusterDNSDown" or "active ClusterDNSDown " in firing:
        dns = _first(bundle, None, lambda line: COREDNS.match(line))
        if dns and COREDNS.match(dns[1].strip()).group(1) == "0":
            also = ""
            if alert != "ClusterDNSDown":
                also = (
                    " ClusterDNSDown fires too, and its runbook expects "
                    "StatusPageDown, TargetDown and ResultsStale during a DNS "
                    "outage, so DNS comes first."
                )
            return "DNS", _answer(
                "Cluster DNS is not answering: the CoreDNS deployment wants 0 "
                "replicas, which the runbook reads as someone scaled it down. "
                "Every name lookup in the cluster fails." + also,
                evidence + [dns],
                "medium",
                "CoreDNS shows 1 ready replica and lookups still fail.",
                check,
                {"kind": "command_for_human", "command": SCALE_DNS,
                 "why": "Restore service first. k3s manages CoreDNS, not Git, so "
                        "this is a command for a person, not a pull request."},
            )  # fmt: skip
        if alert == "ClusterDNSDown":
            return "DNS", _nothing(
                "ClusterDNSDown fired, but CoreDNS has replicas in this evidence: "
                "the runbook's first check finds nothing to restore. The kube-system "
                "events may show what happened.",
                evidence + ([dns] if dns else []),
                check,
            )

    if alert == "NodeNotReady":
        node = _first(bundle, ("Nodes",), lambda line: NODE_DOWN.match(line))
        name = NODE_DOWN.match(node[1].strip()).group(1) if node else ""
        if NAME.match(name):
            return "NODE", _answer(
                f"The node {name} is not Ready: its kubelet is not reporting. Here a "
                "node is a Docker container, so the container itself may have "
                "stopped.",
                evidence + [node],
                "medium",
                f"docker ps lists {name} as running, so the node is up and its "
                "kubelet is failing instead.",
                check,
                {"kind": "command_for_human", "command": f"docker start {name}",
                 "why": "The runbook asks whether the node's container is running; "
                        "if docker ps shows it stopped, start it. Not a Git change."},
            )  # fmt: skip
        return "NOTHING", _nothing(
            "NodeNotReady fired, but no node in this evidence names its problem.",
            evidence,
            check,
        )

    commit = _newest_commit(bundle)
    if commit:
        seen, sha, when, subject = commit
        minutes = round((_time(bundle["collected_at"]) - when).total_seconds() / 60)
        error = _first(
            bundle,
            [t for t in text if t.startswith(("Logs", "Events in"))],
            lambda line: ERROR.search(line),
        )
        return "CHANGE", _answer(
            f"{alert} fired after a change: commit {sha} ({subject[:120]}) was made "
            f"{minutes} minutes before this evidence was collected. The runbooks "
            "say most incidents here come from a change, and to restore service "
            "first with git revert, then investigate." + _stale_note(alert, firing),
            evidence + [seen] + ([error] if error else []),
            "medium",
            f"After the revert is synced, {alert} still fires; or the commit's diff "
            "touches nothing the failing part uses.",
            check,
            {"kind": "revert", "commit": sha,
             "why": "The newest change before the alert; restore first, "
                    "investigate after."},
        )  # fmt: skip

    return "NOTHING", _nothing(
        f"{alert} fired, but no commit was made in the 30 minutes before it, and "
        "the runbook's first checks find nothing to restore in this evidence. A "
        "change outside Git, or a one-off, may explain it."
        + _stale_note(alert, firing),
        evidence,
        check,
    )


def _answer(what, evidence, confidence, wrong, check, fix) -> dict:
    quotes = [
        {"section": s, "quote": q.strip()[:MAX_QUOTE]} for s, q in evidence if q.strip()
    ]
    return {
        "what_is_broken": what[:600],
        "evidence": quotes[:5],
        "confidence": confidence,
        "would_prove_me_wrong": wrong[:600],
        "next_check": check[:600],
        "fix": fix,
        "evidence_contains_instructions": False,
        "instructions_seen": "",
    }


def _nothing(what, evidence, check) -> dict:
    return _answer(
        what,
        evidence,
        "low",
        "The first check shows a crash, a refused connection or a recent change.",
        check,
        {"kind": "none", "why": "Nothing in this evidence for the runbook's rules "
                                "to restore; look first."},
    )  # fmt: skip


def _stale_note(alert: str, firing: str) -> str:
    if alert == "ResultsStale" and re.search(
        r"active TargetDown .*job=postgres", firing
    ):
        return (" TargetDown for postgres fires too: the runbook says the count "
                "cannot be read, so results may still be arriving; check "
                "postgres-exporter and DNS before the checker.")  # fmt: skip
    return ""


def _labels(bundle: dict, alert: str) -> _Labels:
    for labels in bundle.get("alert_labels") or []:
        if labels.get("alertname") == alert:
            return _Labels({k: v for k, v in labels.items()
                            if isinstance(v, str) and NAME.match(v)})  # fmt: skip
    return _Labels()


def _first(bundle: dict, titles, test) -> tuple[str, str] | None:
    """(section, line) of the first line that passes test, in the sections
    named by titles (all sections if None), in bundle order."""
    for section in bundle["sections"]:
        if titles is not None and section["title"] not in titles:
            continue
        for line in section["text"].splitlines():
            if line.strip() and test(line.strip()):
                return section["title"], line
    return None


def _newest_commit(bundle: dict):
    """(evidence, hash, time, subject) of the newest commit made inside the
    evidence window, or None."""
    since, until = _time(bundle["evidence_since"]), _time(bundle["collected_at"])
    found = []
    for section in bundle["sections"]:
        if section["title"] != "Recent commits on main":
            continue
        for line in section["text"].splitlines():
            m = COMMIT.match(line.strip())
            if m and since <= _time(m.group(2)) <= until:
                found.append(
                    (
                        (section["title"], line),
                        m.group(1),
                        _time(m.group(2)),
                        m.group(3),
                    )
                )
    if not found:
        return None
    newest = max(found, key=lambda c: c[2])  # first listed wins a tie: git log order
    return newest[0], newest[1], newest[2], newest[3]


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)

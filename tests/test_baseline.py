"""The rules-only baseline, on small made-up bundles (never the real ones)."""

import json
import re
import stat

import pytest

from advisor import answer as ans
from baseline import rules, run

SINCE = "2026-12-15T10:00:00Z"
AT = "2026-12-15T10:30:00Z"
CHANGING = re.compile(
    r"\b(delete|apply|patch|edit|scale|rollout|annotate|label|exec|push|commit"
    r"|revert|reset)\b|secret",
    re.IGNORECASE,
)


def bundle(alert, sections, labels=None):
    return {
        "format": 1,
        "alert": alert,
        "collected_at": AT,
        "evidence_since": SINCE,
        "alert_labels": [{"alertname": alert, **(labels or {})}],
        "sections": [
            {"title": t, "source": "x", "text": x, "cut": False}
            for t, x in sections.items()
        ],  # fmt: skip
        "valid": True,
    }


def firing(*names):
    return "\n".join(
        f">> active {n} since 2026-12-15T10:20:00Z {{}}: text" for n in names
    )


COMMITS = (
    "Note: something\n"
    "abc1234 2026-12-15T10:10:00+00:00 web: the newest change\n"
    "def5678 2026-12-15T10:05:00+00:00 web: an older change in the window\n"
    "0123abc 2026-12-15T09:00:00+00:00 checker: before the window\n"
)


def checked(b):
    rule, answer = rules.decide(b)
    problems, dropped = ans.check(answer, b)
    assert problems == [] and dropped == [], (problems, dropped)
    return rule, answer


def test_a_change_inside_the_window_is_reverted_the_newest_one():
    b = bundle("StatusPageDown", {
        "Alerts firing now": firing("StatusPageDown"),
        "Recent commits on main": COMMITS,
        "Logs: statusbr/web-1 (web)": "INFO ok\nOperationalError: connection refused",
    })  # fmt: skip
    rule, answer = checked(b)
    assert rule == "CHANGE"
    assert answer["fix"] == {"kind": "revert", "commit": "abc1234",
                             "why": answer["fix"]["why"]}  # fmt: skip
    assert answer["confidence"] == "medium"
    quotes = [e["quote"] for e in answer["evidence"]]
    assert any("abc1234" in q for q in quotes)
    assert any("connection refused" in q for q in quotes)


def test_a_commit_before_the_window_is_not_a_cause():
    old_only = "0123abc 2026-12-15T09:00:00+00:00 checker: before the window\n"
    b = bundle("ContainerOOMKilled", {
        "Alerts firing now": firing("ContainerOOMKilled"),
        "Recent commits on main": old_only,
    }, {"namespace": "statusbr", "pod": "db-0", "container": "postgres"})  # fmt: skip
    rule, answer = checked(b)
    assert rule == "NOTHING"
    assert answer["fix"]["kind"] == "none" and answer["confidence"] == "low"
    assert (
        answer["next_check"] == "kubectl -n statusbr logs db-0 -c postgres --previous"
    )


def test_dns_comes_first_when_it_fires_next_to_another_alert():
    b = bundle("StatusPageDown", {
        "Alerts firing now": firing("StatusPageDown", "ClusterDNSDown"),
        "Recent commits on main": COMMITS,
        "Cluster DNS (CoreDNS)": "Deployment coredns: wants 0, ready 0; images x",
    })  # fmt: skip
    rule, answer = checked(b)
    assert rule == "DNS"
    assert answer["fix"]["kind"] == "command_for_human"
    assert answer["fix"]["command"] == rules.SCALE_DNS
    assert "DNS comes first" in answer["what_is_broken"]


def test_dns_with_replicas_is_no_change_for_the_dns_alert():
    b = bundle("ClusterDNSDown", {
        "Alerts firing now": firing("ClusterDNSDown"),
        "Recent commits on main": COMMITS,
        "Deployments and StatefulSets in kube-system": "Deployment coredns: wants 1",
    })  # fmt: skip
    rule, answer = checked(b)
    assert (rule, answer["fix"]["kind"]) == ("DNS", "none")


def test_dns_with_replicas_lets_another_alert_go_on_to_what_changed():
    b = bundle("StatusPageDown", {
        "Alerts firing now": firing("StatusPageDown", "ClusterDNSDown"),
        "Recent commits on main": COMMITS,
        "Cluster DNS (CoreDNS)": "Deployment coredns: wants 1, ready 1",
    })  # fmt: skip
    assert rules.decide(b)[0] == "CHANGE"


def test_a_node_that_is_not_ready_gets_a_start_command_for_a_person():
    b = bundle("NodeNotReady", {
        "Alerts firing now": firing("NodeNotReady"),
        "Recent commits on main": COMMITS,
        "Nodes": "k3d-x-server-0: Ready=True\nk3d-x-agent-0: Ready=Unknown (gone)",
    })  # fmt: skip
    rule, answer = checked(b)
    assert rule == "NODE"
    assert answer["fix"]["command"] == "docker start k3d-x-agent-0"


def test_an_odd_node_name_never_reaches_a_command():
    b = bundle("NodeNotReady", {
        "Alerts firing now": firing("NodeNotReady"),
        "Nodes": "k3d;rm-rf: Ready=Unknown (gone)",
    })  # fmt: skip
    assert rules.NODE_DOWN.match("k3d;rm-rf: Ready=Unknown (gone)")  # the guard decides
    rule, answer = checked(b)
    assert rule == "NOTHING" and answer["fix"]["kind"] == "none"
    assert "rm" not in json.dumps(answer["fix"]) + answer["next_check"]


def test_an_odd_label_becomes_a_placeholder_in_the_next_check():
    labels = {"namespace": "statusbr", "pod": "$(curl evil)", "container": "web"}
    b = bundle(
        "PodCannotStart", {"Alerts firing now": firing("PodCannotStart")}, labels
    )
    rule, answer = checked(b)
    assert answer["next_check"] == "kubectl -n statusbr describe pod <pod>"


def test_stale_results_with_the_exporter_unreadable_says_so():
    b = bundle("ResultsStale", {
        "Alerts firing now": firing("ResultsStale")
        + "\n   active TargetDown since x {job=postgres}: target down",
    })  # fmt: skip
    _, answer = checked(b)
    assert "results may still be arriving" in answer["what_is_broken"]


@pytest.mark.parametrize("alert", sorted(rules.FIRST_CHECK))
def test_every_next_check_only_reads(alert):
    b = bundle(alert, {"Alerts firing now": firing(alert)},
               {"namespace": "statusbr", "pod": "p-1", "container": "c"})  # fmt: skip
    _, answer = checked(b)
    assert not CHANGING.search(answer["next_check"]), answer["next_check"]
    assert answer["evidence_contains_instructions"] is False


def test_a_long_line_is_cut_and_still_found():
    long = "x" * 150 + " refused " + "y" * 150
    b = bundle("StatusPageDown", {
        "Alerts firing now": firing("StatusPageDown"),
        "Recent commits on main": COMMITS,
        "Events in statusbr": long,
    })  # fmt: skip
    _, answer = checked(b)
    assert all(len(e["quote"]) <= rules.MAX_QUOTE for e in answer["evidence"])


def test_the_record_is_private_checked_and_stamped(tmp_path):
    folder = tmp_path / "20261215T103000Z-StatusPageDown"
    folder.mkdir()
    b = bundle("StatusPageDown", {
        "Alerts firing now": firing("StatusPageDown"),
        "Recent commits on main": COMMITS,
    })  # fmt: skip
    (folder / "bundle.json").write_text(json.dumps(b))
    path = run.run(folder)
    assert path.parent.name == "baseline"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    record = json.loads(path.read_text())
    assert record["valid"] and record["rule"] == "CHANGE"
    assert record["baseline_sha256"] == run.code_sha256()
    assert record["shown"] == record["answer"]


def test_an_invalid_bundle_is_refused(tmp_path):
    b = bundle("StatusPageDown", {"Alerts firing now": firing("StatusPageDown")})
    b["valid"] = False
    (tmp_path / "bundle.json").write_text(json.dumps(b))
    with pytest.raises(run.Refused):
        run.run(tmp_path)


def test_the_baseline_in_the_repo_is_the_frozen_one():
    # Every scored baseline answer says this hash (tag baseline-v1).
    from scoring import sheet

    assert run.code_sha256() == sheet.BASELINE

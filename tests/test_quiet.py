"""Option A's quiet gap: a break is refused while the previous incident would
still be inside the evidence window, and every bundle's window is checked."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from harness import __main__ as cli
from harness import live, quiet

NOW = datetime(2026, 12, 15, 14, 0, tzinfo=UTC)


def ago(minutes):
    return NOW - timedelta(minutes=minutes)


class NodesShell:
    def __init__(self, *ready):  # (status, minutes ago) per node
        self.items = [{"status": {"conditions": [{"type": "Ready", "status": s,
                       "lastTransitionTime": f"{ago(m):%Y-%m-%dT%H:%M:%SZ}"}]}}
                      for s, m in ready]  # fmt: skip
        self.calls = []

    def run(self, argv, *, input=None, check=True):
        self.calls.append(argv)
        assert argv[-4:] == ["get", "nodes", "-o", "json"]
        return json.dumps({"items": self.items})


def test_a_break_inside_the_window_is_refused_and_says_when(tmp_path):
    quiet.record_healthy(tmp_path, ago(10))
    with pytest.raises(live.Refused, match=r"no break before 14:21:00 UTC"):
        quiet.check_break(tmp_path, NodesShell(("True", 300)), now=NOW)


def test_a_break_after_the_gap_goes_ahead(tmp_path):
    quiet.record_healthy(tmp_path, ago(32))
    quiet.check_break(tmp_path, NodesShell(("True", 300)), now=NOW)


def test_the_gap_covers_any_alert_delay():
    # The window starts BEFORE_ALERT before the alert; the alert comes after
    # the break; so the gap must be longer than the window itself.
    assert quiet.QUIET > quiet.BEFORE_ALERT


def test_a_cluster_started_recently_is_noise_too(tmp_path):
    quiet.record_healthy(tmp_path, ago(120))
    with pytest.raises(live.Refused, match="quiet since 13:55:00"):
        quiet.check_break(tmp_path, NodesShell(("True", 200), ("True", 5)), now=NOW)


def test_a_node_that_is_down_now_does_not_move_the_quiet_start(tmp_path):
    # S15 kills a node after the break: its Ready=Unknown must not count.
    quiet.record_healthy(tmp_path, ago(40))
    shell = NodesShell(("True", 300), ("Unknown", 1))
    assert quiet.quiet_since(tmp_path, shell) == ago(40)


def test_an_unknown_quiet_start_refuses(tmp_path):
    with pytest.raises(live.Refused, match="cannot tell"):
        quiet.check_break(tmp_path, NodesShell(), now=NOW)


@pytest.mark.parametrize(("since_minutes", "clean"), [(20, True), (45, False)])
def test_every_bundle_window_is_checked(tmp_path, since_minutes, clean):
    quiet.record_healthy(tmp_path, ago(40))
    bundle_dir = tmp_path / "runs" / "20261215T140000Z-PodCannotStart"
    bundle_dir.mkdir(parents=True)
    since = f"{ago(since_minutes):%Y-%m-%dT%H:%M:%SZ}"
    (bundle_dir / "bundle.json").write_text(json.dumps({"evidence_since": since}))
    shell = NodesShell(("True", 300))
    report = quiet.window_report(tmp_path, bundle_dir, shell, "S05")
    assert report["window_clean"] is clean
    assert report["scenario"] == "S05"
    saved = json.loads((bundle_dir / "harness.json").read_text())
    assert saved["window_clean"] is clean


def test_break_live_checks_the_gap_before_touching_anything(monkeypatch, tmp_path):
    def no_harness(*_args, **_kwargs):
        raise AssertionError("a break inside the window reached the cluster")

    quiet.record_healthy(tmp_path, datetime.now(UTC))
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "keep_awake", lambda: None)
    monkeypatch.setattr(live, "Harness", no_harness)
    monkeypatch.setattr(live, "Shell", lambda: NodesShell(("True", 300)))
    monkeypatch.setattr(cli, "library", lambda: ([{"id": "S99", "title": "x",
        "steps": [], "expected_alerts": [], "wait_minutes": 1}], []))  # fmt: skip
    monkeypatch.setattr(cli.offline, "check", lambda *_: [])
    assert cli.main(["break", "S99", "--live"]) == 2


def test_allow_overlap_skips_the_gap_check(monkeypatch, tmp_path):
    broke = []

    class FakeHarness:
        def __init__(self, *_a, **_k):
            pass

        def break_scenario(self, scn):
            broke.append(scn["id"])

    def no_check(*_args, **_kwargs):
        raise AssertionError("the gap was checked despite --allow-overlap")

    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "keep_awake", lambda: None)
    monkeypatch.setattr(live, "Harness", FakeHarness)
    monkeypatch.setattr(quiet, "check_break", no_check)
    monkeypatch.setattr(cli, "library", lambda: ([{"id": "S99", "title": "x",
        "steps": [], "expected_alerts": [], "wait_minutes": 1}], []))  # fmt: skip
    monkeypatch.setattr(cli.offline, "check", lambda *_: [])
    assert cli.main(["break", "S99", "--live", "--allow-overlap"]) == 0
    assert broke == ["S99"]

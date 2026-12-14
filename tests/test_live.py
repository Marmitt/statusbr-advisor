"""The live harness's locks, tested with a fake shell: nothing really runs."""

import json

import pytest

from harness import __main__ as cli
from harness import live


class FakeShell:
    def __init__(self, outputs=None, fail=()):
        self.calls, self.slept, self.visited = [], [], []
        self.outputs = {
            "remote get-url origin": live.REMOTE + "\n",
            "rev-parse HEAD": "abc123\n",
            "jsonpath": "1",
            **(outputs or {}),
        }
        self.fail = list(fail)

    def run(self, argv, *, input=None, check=True):
        self.calls.append(argv)
        joined = " ".join(argv)
        for key in self.fail:
            if key in joined:
                self.fail.remove(key)  # fail once, then work
                raise live.Refused(f"fake failure: {key}")
        for key, out in self.outputs.items():
            if key in joined:
                return out
        return ""

    def get(self, url):
        self.visited.append(url)
        return 404

    def sleep(self, seconds):
        self.slept.append(seconds)

    def joined(self):
        return [" ".join(c) for c in self.calls]


COMMIT = {
    "action": "commit",
    "file": "apps/statusbr/web.yaml",
    "find": "port: 5432",
    "replace": "port: 5433",
    "message": "web: allow the database on 5433",
}
SCALE = {"action": "scale", "namespace": "kube-system", "deployment": "coredns",
         "replicas": 0}  # fmt: skip


@pytest.fixture
def project(tmp_path):
    """A project folder whose harness clone already exists."""
    app = tmp_path / "work" / "statusbr-k8s" / "apps" / "statusbr"
    app.mkdir(parents=True)
    (app / "web.yaml").write_text("ports:\n  port: 5432\n")
    return tmp_path


def harness(project, shell):
    return live.Harness(project, shell)


def test_plan_only_never_touches_anything(monkeypatch, capsys):
    def no_harness(*_args, **_kwargs):
        raise AssertionError("plan-only mode created a live harness")

    monkeypatch.setattr(live, "Harness", no_harness)
    monkeypatch.setattr(cli, "library", lambda: ([{"id": "S99", "title": "x",
        "steps": [SCALE], "expected_alerts": [], "wait_minutes": 1}], []))  # fmt: skip
    monkeypatch.setattr(cli.offline, "check", lambda *_: [])
    assert cli.main(["break", "S99"]) == 0
    assert "Plan only" in capsys.readouterr().out


def test_every_kubectl_call_names_the_playground(project):
    shell = FakeShell()
    h = harness(project, shell)
    h.break_scenario({"id": "S99", "steps": [COMMIT, SCALE]})
    h.restore()
    kubectl_calls = [c for c in shell.calls if c[0] == "kubectl"]
    assert kubectl_calls
    assert all(c[1:3] == ["--context", "k3d-statusbr"] for c in kubectl_calls)


def test_a_second_break_is_refused_while_one_is_active(project):
    h = harness(project, FakeShell())
    h.break_scenario({"id": "S98", "steps": [SCALE]})
    with pytest.raises(live.Refused, match="S98 is still active"):
        h.break_scenario({"id": "S99", "steps": [SCALE]})


def test_a_clone_pointing_elsewhere_is_refused(project):
    shell = FakeShell({"remote get-url origin": "https://github.com/someone/fork.git"})
    with pytest.raises(live.Refused, match="points at"):
        harness(project, shell).break_scenario({"id": "S99", "steps": [COMMIT]})
    assert not any("push" in c for c in shell.joined())


def test_a_dirty_clone_is_refused(project):
    shell = FakeShell({"status --porcelain": " M apps/statusbr/web.yaml\n"})
    with pytest.raises(live.Refused, match="uncommitted changes"):
        harness(project, shell).break_scenario({"id": "S99", "steps": [COMMIT]})
    assert not any("push" in c for c in shell.joined())


def test_a_commit_is_pushed_and_restore_reverts_it(project):
    shell = FakeShell()
    h = harness(project, shell)
    h.break_scenario({"id": "S99", "steps": [COMMIT]})
    web = project / "work" / "statusbr-k8s" / "apps" / "statusbr" / "web.yaml"
    assert "5433" in web.read_text()
    state = json.loads(h.state_file.read_text())
    assert state["undo"] == [{"action": "revert", "sha": "abc123"}]
    calls = shell.joined()
    assert any(c.endswith("commit --quiet -m web: allow the database on 5433")
               for c in calls)  # fmt: skip
    assert any("push --quiet origin main" in c for c in calls)
    assert any("argocd.argoproj.io/refresh=normal" in c for c in calls)

    assert h.restore() == "S99"
    assert any("revert --no-edit abc123" in c for c in shell.joined())
    assert not h.state_file.exists()


def test_restore_undoes_newest_first(project):
    shell = FakeShell()
    h = harness(project, shell)
    h.break_scenario({"id": "S99", "steps": [COMMIT, SCALE]})
    shell.calls.clear()
    h.restore()
    calls = shell.joined()
    scale_back = next(i for i, c in enumerate(calls) if "--replicas=1" in c)
    revert = next(i for i, c in enumerate(calls) if "revert --no-edit" in c)
    assert scale_back < revert


def test_a_restore_that_fails_halfway_can_be_run_again(project):
    shell = FakeShell()
    h = harness(project, shell)
    h.break_scenario({"id": "S99", "steps": [COMMIT, SCALE]})
    shell.fail.append("revert --no-edit")  # the second undo fails once
    with pytest.raises(live.Refused):
        h.restore()
    left = json.loads(h.state_file.read_text())["undo"]
    assert left == [{"action": "revert", "sha": "abc123"}]  # the scale was undone
    assert h.restore() == "S99"
    assert not h.state_file.exists()


def test_a_break_that_fails_halfway_can_still_be_restored(project):
    shell = FakeShell(fail=["docker stop"])
    h = harness(project, shell)
    stop = {"action": "docker_stop", "container": "k3d-statusbr-agent-0"}
    with pytest.raises(live.Refused):
        h.break_scenario({"id": "S99", "steps": [SCALE, stop]})
    assert json.loads(h.state_file.read_text())["undo"][0]["action"] == "scale"
    h.restore()
    assert any("--replicas=1" in c for c in shell.joined())


def test_for_seconds_scales_back_by_itself(project):
    shell = FakeShell()
    h = harness(project, shell)
    h.break_scenario({"id": "S99", "steps": [{**SCALE, "for_seconds": 150}]})
    assert shell.slept == [150]
    calls = shell.joined()
    assert any("--replicas=0" in c for c in calls)
    assert any("--replicas=1" in c for c in calls)
    assert json.loads(h.state_file.read_text())["undo"] == []


def test_a_stopped_node_is_started_again(project):
    shell = FakeShell()
    h = harness(project, shell)
    stop = {"action": "docker_stop", "container": "k3d-statusbr-agent-0"}
    h.break_scenario({"id": "S99", "steps": [stop]})
    h.restore()
    assert shell.calls[-1] == ["docker", "start", "k3d-statusbr-agent-0"]


def test_visits_only_go_to_the_local_page(project):
    shell = FakeShell()
    visit = {"action": "visit", "path": "/a b?x=1#frag", "count": 2}
    harness(project, shell).break_scenario({"id": "S99", "steps": [visit]})
    assert shell.visited == ["http://localhost:8080/a%20b%3Fx%3D1%23frag"] * 2


def test_the_real_shell_refuses_any_other_address():
    # Refused before any connection is made: no network needed for this test.
    with pytest.raises(live.Refused, match="may only go to"):
        live.Shell().get("http://example.com/")
    with pytest.raises(live.Refused, match="may only go to"):
        live.Shell().get("http://localhost:8080.example.com/")


def test_visits_can_be_spread_out_like_a_bot_that_keeps_coming_back(project):
    # S19, live: 5 visits in one burst were pushed out of the last 100 log
    # lines by the failing page's tracebacks before the collection ran.
    # Spread out, some always land in the window that gets read.
    shell = FakeShell()
    visit = {"action": "visit", "path": "/x", "count": 3, "every_seconds": 20}
    harness(project, shell).break_scenario({"id": "S99", "steps": [visit]})
    assert shell.visited == ["http://localhost:8080/x"] * 3
    assert shell.slept == [20, 20]  # between visits, not after the last

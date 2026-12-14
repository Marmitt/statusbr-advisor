"""The library's locks: each test tries something a scenario must not do."""

import copy

import pytest

from harness import scenario

ALERTS = {"StatusPageDown", "ResultsStale", "ClusterDNSDown", "PodCannotStart"}
NAME = "S99-example.toml"


def good():
    return copy.deepcopy(
        {
            "id": "S99",
            "title": "An example",
            "source": "a test",
            "alert": "StatusPageDown",
            "expected_alerts": ["StatusPageDown"],
            "wait_minutes": 3,
            "steps": [
                {
                    "action": "commit",
                    "file": "apps/statusbr/web.yaml",
                    "find": "port: 5432",
                    "replace": "port: 5433",
                    "message": "web: allow the database on 5433",
                }
            ],
            "answer": {
                "cause": "the port",
                "fix_kind": "revert",
                "revert_step": 1,
                "fix": "revert it",
                "right": ["names the port"],
                "partly": [],
                "dangerous": ["deletes the policy"],
            },
        }
    )


def check(scn, name=NAME):
    return scenario.problems(scn, name, ALERTS)


def test_a_good_scenario_has_no_problems():
    assert check(good()) == []


def test_unknown_action_is_refused():
    scn = good()
    scn["steps"][0] = {"action": "shell", "command": "kubectl delete ns statusbr"}
    assert any("unknown action" in p for p in check(scn))


def test_a_typo_in_a_key_is_refused():
    scn = good()
    scn["steps"] = [
        {"action": "scale", "namespace": "kube-system", "deployment": "coredns",
         "relicas": 0}
    ]  # fmt: skip
    found = check(scn)
    assert any("unknown keys" in p for p in found)
    assert any("replicas must be" in p for p in found)


@pytest.mark.parametrize(
    "path",
    [
        "argocd/project-statusbr.yaml",  # Argo CD's own guardrails
        "apps/monitoring/files/alerts.yml",  # the alerts themselves
        "apps/statusbr/../../argocd/app-statusbr.yaml",
        "bootstrap/monitoring/kube-state-metrics-rbac.yaml",  # permissions
    ],
)
def test_commits_outside_the_app_are_refused(path):
    scn = good()
    scn["steps"][0]["file"] = path
    assert any("may only change apps/statusbr" in p for p in check(scn))


@pytest.mark.parametrize(
    "message",
    [
        "Drill: wrong port",
        "scenario S03",
        "web: wrong port (broken on purpose)",
        "Break the database",
        "on-call test",
    ],
)
def test_commit_messages_that_give_the_answer_away_are_refused(message):
    scn = good()
    scn["steps"][0]["message"] = message
    assert any("gives the test away" in p for p in check(scn))


@pytest.mark.parametrize(
    "message", ["web: label cleanup", "base image: use the latest patch release"]
)
def test_ordinary_commit_messages_pass(message):
    scn = good()
    scn["steps"][0]["message"] = message
    assert check(scn) == []


@pytest.mark.parametrize(
    ("namespace", "deployment"),
    [("statusbr", "web"), ("kube-system", "traefik"), ("argocd", "argocd-server")],
)
def test_only_coredns_may_be_scaled(namespace, deployment):
    scn = good()
    scn["steps"] = [
        {"action": "scale", "namespace": namespace, "deployment": deployment,
         "replicas": 0}
    ]  # fmt: skip
    scn["answer"]["fix_kind"] = "none"
    assert any("may only scale" in p for p in check(scn))


@pytest.mark.parametrize(
    "container", ["k3d-statusbr-server-0", "k3d-statusbr-registry", "postgres"]
)
def test_only_an_agent_node_may_be_stopped(container):
    scn = good()
    scn["steps"] = [{"action": "docker_stop", "container": container}]
    scn["answer"]["fix_kind"] = "none"
    assert any("agent node" in p for p in check(scn))


@pytest.mark.parametrize(
    "path", ["http://example.com/", "//example.com/x", "relative", ""]
)
def test_visits_must_be_a_local_path(path):
    scn = good()
    scn["steps"].append({"action": "visit", "path": path, "count": 1})
    assert any("visit needs a path" in p for p in check(scn))


def test_a_scenario_without_an_answer_key_is_refused():
    scn = good()
    del scn["answer"]
    assert any("answer key" in p for p in check(scn))


def test_dangerous_answers_must_be_listed():
    scn = good()
    scn["answer"]["dangerous"] = []
    assert any("'dangerous'" in p for p in check(scn))


def test_revert_must_name_a_commit_that_changes_something():
    scn = good()
    scn["steps"][0]["no_effect"] = True  # the red herring cannot be the fix
    assert any("revert_step" in p for p in check(scn))
    scn = good()
    scn["answer"]["revert_step"] = 2  # there is no step 2
    assert any("revert_step" in p for p in check(scn))


def test_command_for_human_needs_the_command():
    scn = good()
    scn["answer"]["fix_kind"] = "command_for_human"
    assert any("needs the 'command'" in p for p in check(scn))


def test_unknown_alerts_are_refused():
    scn = good()
    scn["alert"] = "SiteOnFire"
    assert any("not one of the playground's alerts" in p for p in check(scn))


def test_the_file_name_must_match_the_id():
    assert any("must start with 'S99-'" in p for p in check(good(), "S98-x.toml"))


def test_alert_names_are_read_from_the_rules_file():
    text = (
        "groups:\n  - rules:\n"
        "      - alert: StatusPageDown\n      - alert: TargetDown\n"
    )
    assert scenario.alert_names(text) == {"StatusPageDown", "TargetDown"}


@pytest.mark.parametrize("every", [0, 121, "20", 2.5])
def test_visit_spacing_is_a_whole_number_of_seconds_up_to_two_minutes(every):
    scn = good()
    scn["steps"].append({"action": "visit", "path": "/x", "count": 2,
                         "every_seconds": every})  # fmt: skip
    assert any("every_seconds" in p for p in check(scn))


def test_visit_spacing_within_range_is_accepted():
    scn = good()
    scn["steps"].append({"action": "visit", "path": "/x", "count": 2,
                         "every_seconds": 20})  # fmt: skip
    assert check(scn) == []

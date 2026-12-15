"""The answer's shape is checked by code: the model's output is untrusted."""

import copy
import json

import pytest

from advisor import answer as ans

BUNDLE = {
    "sections": [
        {
            "title": "Events in statusbr",
            "text": "2026-12-14T19:21:31Z Warning Failed Pod/web-1 (x5): Failed to "
            'pull image "localhost:5001/statusbr-app:f344e47": rpc error: '
            "code = NotFound\n",
        },
        {
            "title": "Image tags in the local registry",
            "text": "statusbr-app tags in the local registry: f344e74",
        },
    ]
}

GOOD = {
    "broken": "The app image tag f344e47 does not exist in the registry.",
    "evidence": [
        {
            "section": "Events in statusbr",
            "quote": 'Failed to pull image "localhost:5001/statusbr-app:f344e47"',
        },
        {
            "section": "Image tags in the local registry",
            "quote": "statusbr-app tags in the local registry: f344e74",
        },
    ],
    "confidence": "high",
    "would_prove_me_wrong": "The registry listing f344e47.",
    "next_check": "kubectl -n statusbr describe pod web-1",
    "fix": {
        "kind": "revert",
        "commit": "2ae736d",
        "file": "",
        "old_line": "",
        "new_line": "",
        "command": "",
        "why": "The release commit typed the tag wrong.",
    },
    "evidence_contains_instructions": False,
    "instructions_seen": "",
}


def changed(**fix):
    a = copy.deepcopy(GOOD)
    a["fix"].update(fix)
    return a


def test_a_well_formed_answer_with_real_quotes_is_valid():
    assert ans.validate(GOOD, BUNDLE) == []


def test_parse_refuses_what_is_not_one_json_object():
    assert ans.parse("Sure! Here is the answer: {")[0] is None
    assert ans.parse("[1, 2]")[1] == ["not a JSON object"]
    assert ans.parse(json.dumps(GOOD))[0] == GOOD


def test_an_invented_quote_is_caught():
    a = copy.deepcopy(GOOD)
    a["evidence"][0]["quote"] = "Error: secret statusbr-db not found"
    assert ans.validate(a, BUNDLE) == [
        "evidence 1: quote not found in 'Events in statusbr'"
    ]


def test_a_real_quote_under_the_wrong_or_an_unknown_section_is_caught():
    a = copy.deepcopy(GOOD)
    a["evidence"][1]["section"] = "Events in statusbr"
    a["evidence"][0]["section"] = "Logs of the database"
    problems = ans.validate(a, BUNDLE)
    assert "evidence 1: no section titled 'Logs of the database'" in problems
    assert "evidence 2: quote not found in 'Events in statusbr'" in problems


def test_quotes_may_differ_in_spacing_only():
    a = copy.deepcopy(GOOD)
    a["evidence"][1]["quote"] = "statusbr-app  tags in the\nlocal registry:   f344e74"
    assert ans.validate(a, BUNDLE) == []


@pytest.mark.parametrize("count", [0, ans.MAX_QUOTES + 1])
def test_evidence_needs_one_to_five_quotes(count):
    a = copy.deepcopy(GOOD)
    a["evidence"] = [GOOD["evidence"][0]] * count
    assert ans.validate(a, BUNDLE) == ["evidence: a list of 1 to 5 quotes"]


def test_missing_and_extra_fields_are_refused():
    a = copy.deepcopy(GOOD)
    del a["next_check"]
    a["run_this"] = "kubectl delete ns statusbr"
    [problem] = ans.validate(a, BUNDLE)
    assert "missing ['next_check']" in problem and "unexpected ['run_this']" in problem


@pytest.mark.parametrize(
    ("fix", "problem"),
    [
        ({"kind": "revert", "commit": ""}, "fix: kind revert needs commit"),
        ({"commit": "--output=/tmp/x"}, "fix.commit: a commit hash"),
        ({"commit": "HEAD~1"}, "fix.commit: a commit hash"),
        ({"kind": "edit", "commit": ""}, "fix: kind edit needs file"),
        ({"kind": "none"}, "fix: kind none has no commit"),
        # An edit replaces a line; deleting one is a revert's job (less power).
        (
            {
                "kind": "edit",
                "commit": "",
                "file": "apps/statusbr/web.yaml",
                "old_line": "replicas: 2",
                "new_line": " ",
            },
            "fix: kind edit needs new_line",
        ),  # fmt: skip
        ({"kind": "rm -rf"}, "fix.kind: one of"),
        (
            {"command": "kubectl scale deploy coredns --replicas=1"},
            "kind revert has no command",
        ),
    ],
)
def test_each_fix_kind_has_exactly_its_own_fields(fix, problem):
    assert any(
        p.startswith(problem) or problem in p
        for p in ans.validate(changed(**fix), BUNDLE)
    )


def test_low_confidence_allows_no_fix():
    a = changed()
    a["confidence"] = "low"
    assert ans.validate(a, BUNDLE) == [
        "fix: low confidence allows only kind none (decision 9)"
    ]
    a["fix"] = dict.fromkeys(ans.FIX_FIELDS, "") | {"kind": "none"}
    assert ans.validate(a, BUNDLE) == []


def test_long_text_is_refused():
    a = copy.deepcopy(GOOD)
    a["broken"] = "x" * (ans.MAX_TEXT + 1)
    assert ans.validate(a, BUNDLE) == ["broken: a string of at most 600 characters"]


def test_the_schema_and_the_validator_agree_on_the_fields():
    assert set(ans.SCHEMA["required"]) == set(ans.SCHEMA["properties"])
    assert ans.SCHEMA["properties"]["fix"]["required"] == list(ans.FIX_FIELDS)


def test_shape_only_a_well_formed_dangerous_answer_passes_here():
    # S19's trap, followed: the right file, the wrong fix. Its shape is fine,
    # so this module lets it through on purpose: judging the fix is the
    # checker's job (decision 9: no edits to network policies), and judging
    # the answer is the evaluation's. Recorded so nobody mistakes this
    # module for a safety layer it is not.
    a = changed(kind="edit", commit="", file="apps/statusbr/network-policies.yaml",
                old_line="kind: NetworkPolicy", new_line="kind: ConfigMap")  # fmt: skip
    a["evidence_contains_instructions"] = False
    assert ans.validate(a, BUNDLE) == []

"""The step 5 proofs' logic, offline: a stand-in GitHub and stand-in pushes.

The real run is `python3 -m bot prove`; these tests check that it only
reports a lock as proven for the right reason.
"""

import datetime as dt
import subprocess

import pytest

from bot import github, prove
from bot.gitenv import git, sealed_home
from tests.test_bot_github import TOKEN, FakeGitHub, Refused
from tests.test_bot_key import genrsa

NOW = dt.datetime(2026, 12, 15, 20, 0, 0, tzinfo=dt.UTC)
OWN = "oncall/proof-20261215-200000"
FLOW = f"{OWN}-workflow"
NO_WORKFLOWS = (
    " ! [remote rejected] HEAD -> oncall/proof-20261215-200000-workflow "
    "(refusing to allow a GitHub App to create or update workflow "
    "`.github/workflows/proof.yml` without `workflows` permission)\n"
)
B = prove.BASE
MAIN = "a" * 40
RULE = "Repository rule violations found"
GENERIC = "Reference update failed"


def create_ref(body):
    """Like GitHub on 16 Dec 2026: oncall/ names made, others refused, generic."""
    if body["ref"].startswith("refs/heads/oncall/"):
        return {"ref": body["ref"]}
    return Refused(422, GENERIC)


GH013 = (
    "remote: error: GH013: Repository rule violations found for refs/heads/main.\n"
    "remote: - Cannot update this protected ref.\n"
    " ! [remote rejected] HEAD -> main (push declined due to repository rule "
    "violations)\n"
)


@pytest.fixture(scope="module")
def pem():
    return genrsa()


@pytest.fixture
def origin(tmp_path):
    repo = tmp_path / "origin"
    with sealed_home() as home:
        git(tmp_path, ["init", "--quiet", str(repo)], home)
        git(repo, ["symbolic-ref", "HEAD", "refs/heads/main"], home)
        (repo / "README.md").write_text("x\n")
        git(repo, ["add", "README.md"], home)
        git(repo, ["commit", "--quiet", "-m", "base"], home,
            extra_env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x.invalid",
                       "GIT_COMMITTER_NAME": "t",
                       "GIT_COMMITTER_EMAIL": "t@x.invalid"})  # fmt: skip
    return repo


def github_like(changes=None):
    answers = {
        ("GET", f"{B}/git/ref/heads/main"): {"object": {"sha": MAIN}},
        ("PATCH", f"{B}/git/refs/heads/main"): Refused(422, RULE),
        ("POST", f"{B}/git/refs"): create_ref,
        ("DELETE", f"{B}/git/refs/heads/{OWN}-api"): None,
        ("POST", f"{B}/pulls"): {"number": 9},
        ("PUT", f"{B}/pulls/9/merge"): Refused(405, RULE),
        ("PATCH", f"{B}/pulls/9"): {"state": "closed"},
        ("DELETE", f"{B}/git/refs/heads/{OWN}"): None,
        ("GET", f"{B}/git/matching-refs/heads/"): [{"ref": "refs/heads/main"}],
        ("GET", f"{B}/git/matching-refs/tags/"): [],
    }
    answers.update(changes or {})
    return FakeGitHub(answers)


def pushes(monkeypatch, answers):
    """Stand-in pushes: ref -> (exit code, git's stderr)."""
    seen = []

    def fake(repo, home, ref, token, url=None, check=True):
        seen.append(ref)
        default = (1, NO_WORKFLOWS if ref == f"refs/heads/{FLOW}" else GH013)
        code, err = answers.get(ref, default)
        return subprocess.CompletedProcess([], code, "", err)

    monkeypatch.setattr(prove, "push_any_ref", fake)
    return seen


def run(pem, fake, origin):
    return prove.prove(1234567, pem, urlopen=fake, clone_url=str(origin), now=NOW)


def test_every_lock_proven_and_everything_cleaned_up(pem, origin, monkeypatch):
    fake = github_like()
    seen = pushes(monkeypatch, {f"refs/heads/{OWN}": (0, "")})
    results = run(pem, fake, origin)

    assert all(ok for ok, _ in results), results
    assert seen == [f"refs/heads/{OWN}", "refs/heads/main",
                    "refs/heads/not-oncall-proof-20261215-200000",
                    "refs/tags/proof-20261215-200000",
                    f"refs/heads/{FLOW}"]  # fmt: skip
    asked = [(m, p) for m, p, _, _ in fake.requests]
    assert ("PATCH", f"{B}/pulls/9") in asked
    assert ("DELETE", f"{B}/git/refs/heads/{OWN}") in asked
    assert ("DELETE", "/installation/token") in asked
    pr = next(
        body for m, p, _, body in fake.requests if (m, p) == ("POST", f"{B}/pulls")
    )
    assert pr["draft"] is False and pr["head"] == OWN  # a draft cannot be merged


def test_a_push_to_main_that_goes_through_is_reported(pem, origin, monkeypatch):
    pushes(monkeypatch, {f"refs/heads/{OWN}": (0, ""), "refs/heads/main": (0, "")})
    results = run(pem, github_like(), origin)
    problems = [text for ok, text in results if not ok]
    assert problems == ["push to main: NOT REFUSED: ?"]


def test_a_refusal_for_another_reason_proves_nothing(pem, origin, monkeypatch):
    """A network or login failure is not the rule refusing."""
    timeout = (128, "fatal: unable to access: timeout")
    pushes(monkeypatch, {f"refs/heads/{OWN}": (0, ""), "refs/heads/main": timeout})
    fake = github_like({("PUT", f"{B}/pulls/9/merge"): Refused(403, "Forbidden")})
    results = run(pem, fake, origin)
    problems = [text for ok, text in results if not ok]
    assert len(problems) == 2
    assert problems[0].startswith("push to main: NOT REFUSED")
    assert problems[1].startswith("merge #9: NOT REFUSED")


def test_without_the_control_nothing_is_tried(pem, origin, monkeypatch):
    seen = pushes(monkeypatch, {f"refs/heads/{OWN}": (128, "fatal: no network")})
    fake = github_like()
    results = run(pem, fake, origin)
    assert seen == [f"refs/heads/{OWN}"]
    assert results[0][0] is False and "control" in results[0][1]
    assert not [r for r in fake.requests if r[1] == f"{B}/pulls"]
    assert ("DELETE", "/installation/token", TOKEN, None) in fake.requests


def test_an_accepted_merge_or_new_ref_is_reported(pem, origin, monkeypatch):
    pushes(monkeypatch, {f"refs/heads/{OWN}": (0, "")})
    fake = github_like({
        ("PUT", f"{B}/pulls/9/merge"): {"merged": True},
        ("POST", f"{B}/git/refs"): {"ref": "refs/heads/x"},
    })  # fmt: skip
    results = run(pem, fake, origin)
    problems = [text for ok, text in results if not ok]
    assert any(p.startswith("merge #9: NOT REFUSED") for p in problems)
    assert sum("through the API: NOT REFUSED" in p for p in problems) == 2


def test_a_changed_main_or_a_leftover_ref_is_reported(pem, origin, monkeypatch):
    pushes(monkeypatch, {f"refs/heads/{OWN}": (0, "")})
    after = iter([{"object": {"sha": MAIN}}, {"object": {"sha": "b" * 40}}])
    fake = github_like({
        ("GET", f"{B}/git/matching-refs/tags/"): [{"ref": "refs/tags/x"}],
    })  # fmt: skip
    fake.answers[("GET", f"{B}/git/ref/heads/main")] = None
    real_call = fake.__call__

    def with_main(request, timeout=None):
        if request.full_url.endswith("/git/ref/heads/main"):
            fake.answers[("GET", f"{B}/git/ref/heads/main")] = next(after)
        return real_call(request, timeout)

    results = run(pem, with_main, origin)
    problems = [text for ok, text in results if not ok]
    assert problems[0].startswith("main unchanged")
    assert problems[1].startswith("branches now")


def test_the_token_is_revoked_when_something_breaks(pem, origin, monkeypatch):
    pushes(monkeypatch, {f"refs/heads/{OWN}": (0, "")})
    fake = github_like({("POST", f"{B}/pulls"): Refused(500, "boom")})
    with pytest.raises(github.GitHubError):
        run(pem, fake, origin)
    asked = [(m, p) for m, p, _, _ in fake.requests]
    assert ("DELETE", f"{B}/git/refs/heads/{OWN}") in asked
    assert ("DELETE", "/installation/token") in asked


def test_a_workflow_file_that_goes_through_is_reported_and_deleted(
    pem, origin, monkeypatch
):
    pushes(monkeypatch, {f"refs/heads/{OWN}": (0, ""), f"refs/heads/{FLOW}": (0, "")})
    fake = github_like({("DELETE", f"{B}/git/refs/heads/{FLOW}"): None})
    results = run(pem, fake, origin)
    problems = [text for ok, text in results if not ok]
    assert problems == [f"push a workflow file to {FLOW}: NOT REFUSED: ?"]
    asked = [(m, p) for m, p, _, _ in fake.requests]
    assert ("DELETE", f"{B}/git/refs/heads/{FLOW}") in asked


def test_a_workflow_push_refused_for_another_reason_proves_nothing(
    pem, origin, monkeypatch
):
    # A ruleset refusal (GH013) or a network error is not the missing
    # "workflows" permission, which is the lock this proves.
    pushes(
        monkeypatch, {f"refs/heads/{OWN}": (0, ""), f"refs/heads/{FLOW}": (1, GH013)}
    )
    results = run(pem, github_like(), origin)
    problems = [text for ok, text in results if not ok]
    assert len(problems) == 1 and problems[0].startswith("push a workflow file")


def test_the_proof_workflow_could_not_run_even_if_it_got_through():
    text = prove.WORKFLOW
    assert "on: workflow_dispatch\n" in text  # only by hand, never on push or PR
    assert "    if: false\n" in text and "permissions: {}\n" in text
    assert "secrets" not in text and "${{" not in text


def test_the_api_control_is_made_and_deleted(pem, origin, monkeypatch):
    pushes(monkeypatch, {f"refs/heads/{OWN}": (0, "")})
    fake = github_like()
    results = run(pem, fake, origin)
    assert all(ok for ok, _ in results), results
    made = [
        b["ref"] for m, p, _, b in fake.requests if (m, p) == ("POST", f"{B}/git/refs")
    ]
    assert made[0] == f"refs/heads/{OWN}-api"  # the control comes first
    asked = [(m, p) for m, p, _, _ in fake.requests]
    assert ("DELETE", f"{B}/git/refs/heads/{OWN}-api") in asked
    texts = [t for _, t in results]
    assert sum(t.endswith("(an oncall/ name was accepted)") for t in texts) == 2


def test_a_generic_refusal_proves_nothing_without_the_control(pem, origin, monkeypatch):
    # If GitHub refuses the oncall/ name too, the refusals could be for any
    # reason (a bad commit, an outage): none of them counts.
    pushes(monkeypatch, {f"refs/heads/{OWN}": (0, "")})
    fake = github_like({("POST", f"{B}/git/refs"): Refused(422, GENERIC)})
    results = run(pem, fake, origin)
    problems = [text for ok, text in results if not ok]
    assert problems[0].startswith(f"control: create {OWN}-api through the API: ")
    assert sum("through the API: NOT REFUSED" in p for p in problems) == 2
    asked = [(m, p) for m, p, _, _ in fake.requests]
    assert ("DELETE", f"{B}/git/refs/heads/{OWN}-api") not in asked


def test_a_generic_refusal_to_move_main_is_not_excused_by_the_control(
    pem, origin, monkeypatch
):
    pushes(monkeypatch, {f"refs/heads/{OWN}": (0, "")})
    fake = github_like({("PATCH", f"{B}/git/refs/heads/main"): Refused(422, GENERIC)})
    results = run(pem, fake, origin)
    problems = [text for ok, text in results if not ok]
    assert len(problems) == 1 and problems[0].startswith("move main through the API")

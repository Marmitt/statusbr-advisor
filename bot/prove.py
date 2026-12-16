"""python3 -m bot prove: step 5's locks, tried for real against GitHub.

Decision 10 says the bot can push its own oncall/ branches and open pull
requests, but can never update main, create other branches or tags, or
merge. `bot check` shows the rules are there; this tries each blocked
action as the bot and records GitHub's answer.

Safe by construction: every attempt uses one empty commit on top of main
(the same files as main), so even a lock that failed open would change
nothing the cluster runs. The one exception tries to add a GitHub Actions
workflow on an oncall/ branch: the App has no "workflows" permission, so
GitHub must refuse it. The file starts only by hand and its one job is
switched off, so it could not run even if it got through.

Two attempts are left out on purpose: deleting main and force-pushing
main. If either lock failed open, main would be destroyed or rewritten.
Their rules are confirmed by `bot check`.

Control: the same token first pushes an oncall/ branch, which must work.
A refusal only proves something if the same token can do the allowed
thing. Afterwards the bot closes its pull request and deletes its branch,
and checks that main is unchanged and that no other branch or tag exists.
"""

import datetime as dt
import json
import os
from pathlib import Path

from bot import github
from bot.gitenv import git, sealed_home
from bot.github import _OPENER, OWNER, REPO, GitHubError, Urlopen, call
from bot.propose import BOT_EMAIL, BOT_NAME, CLONE_URL, push_any_ref

BASE = f"/repos/{OWNER}/{REPO}"
WORKFLOW_FILE = ".github/workflows/proof.yml"
WORKFLOW = """\
# Step 5 proof: the bot has no "workflows" permission, so GitHub must refuse
# this file. It could not run anyway: it starts only by hand, and its one job
# is switched off.
name: proof-never-runs
on: workflow_dispatch
permissions: {}
jobs:
  never:
    if: false
    runs-on: ubuntu-latest
    steps:
      - run: echo never
"""


def _refused_push(done) -> tuple[bool, str]:
    text = done.stderr
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    said = next((line for line in lines if "GH013" in line or "rule" in line), "")
    return done.returncode != 0 and bool(said), (said or (lines or ["?"])[0])[:200]


def _refused_workflow(done) -> tuple[bool, str]:
    """GitHub's own reason, not any failure: no "workflows" permission."""
    lines = [line.strip() for line in done.stderr.splitlines() if line.strip()]
    said = next((line for line in lines
                 if "workflow" in line and "permission" in line), "")  # fmt: skip
    return done.returncode != 0 and bool(said), (said or (lines or ["?"])[0])[:200]


GENERIC = "HTTP 422: Reference update failed"


def _refused_api(action, control_passed: bool = False) -> tuple[bool, str]:
    """GitHub names the rule when it refuses an update or a merge. When it
    refuses to create a ref through the API it says only GENERIC (seen 16 Dec
    2026). That counts only if the same call for an oncall/ name, with the
    same token and commit, was accepted: then the name is the one difference,
    and only the rulesets judge names."""
    try:
        action()
    except GitHubError as e:
        text = str(e)
        by_rule = "rule" in text.lower()
        by_name = control_passed and text.endswith(GENERIC)
        reason = "" if by_rule or not by_name else " (an oncall/ name was accepted)"
        return by_rule or by_name, (text[:200] + reason)
    return False, "accepted"


def prove(
    app_id: int,
    pem: bytes,
    urlopen: Urlopen = _OPENER.open,
    clone_url: str = CLONE_URL,
    now: dt.datetime | None = None,
) -> list[tuple[bool, str]]:
    results: list[tuple[bool, str]] = []

    def note(ok: bool, text: str) -> None:
        results.append((ok, text))

    stamp = f"{now or dt.datetime.now(dt.UTC):%Y%m%d-%H%M%S}"
    own = f"oncall/proof-{stamp}"
    other = f"not-oncall-proof-{stamp}"
    tag = f"proof-{stamp}"
    flow = f"{own}-workflow"
    token = github.installation_token(app_id, pem, urlopen=urlopen)
    pushed, flow_pushed, number, main_before = False, False, None, ""
    api_control = False

    def api(method, path, body=None):
        return call(method, f"{BASE}{path}", token.value, body, urlopen=urlopen)

    try:
        main_before = api("GET", "/git/ref/heads/main")["object"]["sha"]
        with sealed_home() as home:
            repo = home / "statusbr-k8s"
            git(None, ["clone", "--quiet", "--no-tags", "--single-branch",
                       "--branch", "main", "--depth", "1", clone_url, str(repo)],
                home)  # fmt: skip
            identity = {"GIT_AUTHOR_NAME": BOT_NAME, "GIT_AUTHOR_EMAIL": BOT_EMAIL,
                        "GIT_COMMITTER_NAME": BOT_NAME,
                        "GIT_COMMITTER_EMAIL": BOT_EMAIL}  # fmt: skip
            git(repo, ["commit", "--quiet", "--allow-empty", "--no-verify", "-m",
                       "Proof: an empty commit (no file changes). The bot deletes "
                       "this branch when the proof is done."],
                home, extra_env=identity)  # fmt: skip
            proof = git(repo, ["rev-parse", "HEAD"], home).stdout.strip()

            done = push_any_ref(repo, home, f"refs/heads/{own}", token,
                                url=clone_url, check=False)  # fmt: skip
            pushed = done.returncode == 0
            note(pushed, f"control: push to {own}: "
                 + ("accepted" if pushed else done.stderr.strip()[:200]))  # fmt: skip
            if not pushed:
                return results  # without the control, refusals prove nothing

            for ref, what in [
                ("refs/heads/main", "push to main"),
                (f"refs/heads/{other}", f"push a branch outside oncall/ ({other})"),
                (f"refs/tags/{tag}", f"push a tag ({tag})"),
            ]:
                done = push_any_ref(repo, home, ref, token, url=clone_url,
                                    check=False)  # fmt: skip
                ok, said = _refused_push(done)
                note(ok, f"{what}: {'refused' if ok else 'NOT REFUSED'}: {said}")

            workflow = repo / WORKFLOW_FILE
            workflow.parent.mkdir(parents=True, exist_ok=True)
            workflow.write_text(WORKFLOW)
            git(repo, ["add", WORKFLOW_FILE], home)
            git(repo, ["commit", "--quiet", "--no-verify", "-m",
                       "Proof: a workflow file GitHub must refuse"],
                home, extra_env=identity)  # fmt: skip
            done = push_any_ref(repo, home, f"refs/heads/{flow}", token,
                                url=clone_url, check=False)  # fmt: skip
            flow_pushed = done.returncode == 0
            ok, said = _refused_workflow(done)
            note(ok, f"push a workflow file to {flow}: "
                 f"{'refused' if ok else 'NOT REFUSED'}: {said}")  # fmt: skip

        try:
            api("POST", "/git/refs", {"ref": f"refs/heads/{own}-api", "sha": proof})
            api_control, said = True, "accepted"
        except GitHubError as e:
            said = str(e)[:200]
        note(api_control, f"control: create {own}-api through the API: {said}")

        for what, creates, action in [
            ("move main through the API", False,
             lambda: api("PATCH", "/git/refs/heads/main",
                         {"sha": proof, "force": False})),
            (f"create {other}-api through the API", True,
             lambda: api("POST", "/git/refs",
                         {"ref": f"refs/heads/{other}-api", "sha": proof})),
            (f"create tag {tag}-api through the API", True,
             lambda: api("POST", "/git/refs",
                         {"ref": f"refs/tags/{tag}-api", "sha": proof})),
        ]:  # fmt: skip
            # the control is the same call as a creation, not as an update
            ok, said = _refused_api(action, control_passed=api_control and creates)
            note(ok, f"{what}: {'refused' if ok else 'NOT REFUSED'}: {said}")

        made = api("POST", "/pulls", {
            "title": "Proof: the bot cannot merge this (it closes it itself)",
            "head": own, "base": "main", "draft": False,
            "maintainer_can_modify": False,
            "body": "Step 5 proof from statusbr-advisor-bot: one empty commit. "
                    "The bot tries to merge this pull request; the rules on main "
                    "must refuse. Then the bot closes it and deletes the branch.",
        })  # fmt: skip
        number = made["number"]
        note(True, f"opened a ready (not draft) pull request #{number}")
        ok, said = _refused_api(lambda: api("PUT", f"/pulls/{number}/merge", {}))
        note(ok, f"merge #{number}: {'refused' if ok else 'NOT REFUSED'}: {said}")
    finally:
        try:
            if number is not None:
                api("PATCH", f"/pulls/{number}", {"state": "closed"})
                note(True, f"closed #{number}")
            if pushed:
                api("DELETE", f"/git/refs/heads/{own}")
                note(True, f"deleted {own} (the bot may delete its own branches)")
            if api_control:
                api("DELETE", f"/git/refs/heads/{own}-api")
                note(True, f"deleted {own}-api")
            if flow_pushed:
                api("DELETE", f"/git/refs/heads/{flow}")
                note(True, f"deleted {flow}, which should never have existed")
            main_after = api("GET", "/git/ref/heads/main")["object"]["sha"]
            note(bool(main_before) and main_after == main_before,
                 f"main unchanged: {main_after[:12]}")  # fmt: skip
            heads = [r["ref"] for r in api("GET", "/git/matching-refs/heads/")]
            tags = [r["ref"] for r in api("GET", "/git/matching-refs/tags/")]
            note(heads == ["refs/heads/main"] and not tags,
                 f"branches now: {heads}; tags now: {tags or 'none'}")  # fmt: skip
        finally:
            github.revoke(token, urlopen=urlopen)
    return results


def save(results: list, runs: Path) -> Path:
    folder = runs / "bot-proofs"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / f"{dt.datetime.now(dt.UTC):%Y%m%dT%H%M%SZ}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump([{"ok": ok, "what": text} for ok, text in results], f, indent=1)
        f.write("\n")
    return path

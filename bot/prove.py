"""python3 -m bot prove: step 5's locks, tried for real against GitHub.

Decision 10 says the bot can push its own oncall/ branches and open pull
requests, but can never update main, create other branches or tags, or
merge. `bot check` shows the rules are there; this tries each blocked
action as the bot and records GitHub's answer.

Safe by construction: every attempt uses one empty commit on top of main
(the same files as main), so even a lock that failed open would change
nothing the cluster runs. Two attempts are left out on purpose: deleting
main and force-pushing main. If either lock failed open, main would be
destroyed or rewritten. Their rules are confirmed by `bot check`.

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


def _refused_push(done) -> tuple[bool, str]:
    text = done.stderr
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    said = next((line for line in lines if "GH013" in line or "rule" in line), "")
    return done.returncode != 0 and bool(said), (said or (lines or ["?"])[0])[:200]


def _refused_api(action) -> tuple[bool, str]:
    try:
        action()
    except GitHubError as e:
        return "rule" in str(e).lower(), str(e)[:200]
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
    token = github.installation_token(app_id, pem, urlopen=urlopen)
    pushed, number, main_before = False, None, ""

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

        for what, action in [
            ("move main through the API",
             lambda: api("PATCH", "/git/refs/heads/main",
                         {"sha": proof, "force": False})),
            (f"create {other}-api through the API",
             lambda: api("POST", "/git/refs",
                         {"ref": f"refs/heads/{other}-api", "sha": proof})),
            (f"create tag {tag}-api through the API",
             lambda: api("POST", "/git/refs",
                         {"ref": f"refs/tags/{tag}-api", "sha": proof})),
        ]:  # fmt: skip
            ok, said = _refused_api(action)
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

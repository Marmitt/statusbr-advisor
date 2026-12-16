"""From a checked answer to a draft pull request on statusbr-k8s.

python3 -m bot propose RECORD [--open]

Without --open (the default) nothing leaves the laptop except an anonymous
clone of the public repository: the bot checks the fix, commits it in a
throwaway clone and prints the title, the text and the change it would
send. With --open it also pushes one `oncall/...` branch and opens a draft
pull request, with a 1-hour token that is revoked straight afterwards.

The push carries the bot's token and nothing else: git runs sealed off
from this Mac's settings (bot/gitenv.py), the remote address holds no
credential, and the token reaches git only through an askpass script that
reads it from git's own environment. The token is never on a command line,
in a file, or in the clone's config.
"""

import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path

from advisor import answer
from bot import checker, github, pr
from bot.gitenv import git, sealed_home
from bot.github import _OPENER, OWNER, REPO, Urlopen

CLONE_URL = f"https://github.com/{OWNER}/{REPO}.git"  # public: no login to read
BOT_NAME = "statusbr-advisor-bot[bot]"
BOT_EMAIL = "statusbr-advisor-bot[bot]@users.noreply.github.com"
BRANCH = re.compile(r"^oncall/\d{8}-\d{6}-[A-Za-z][A-Za-z0-9]{0,62}$")
WHEN = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
MODEL = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
FOLDER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")  # runs/<time>-<alert>
# git asks for a username, then a password: the token is the password. It is
# given only to the two prompts git shows for github.com itself; any other
# host (a redirect, a changed remote) gets nothing, and the push fails.
ASKPASS = """#!/bin/sh
case "$1" in
  "Username for 'https://github.com': ") echo x-access-token ;;
  "Password for 'https://x-access-token@github.com': ") printf '%s\\n' "$BOT_TOKEN" ;;
  *) exit 1 ;;
esac
"""


class ProposeError(Exception):
    pass


def _load(record_path: Path, runs: Path) -> tuple[dict, dict]:
    record = json.loads(record_path.read_text())
    if not record.get("valid") or not record.get("shown"):
        raise ProposeError("this answer was refused by the advisor's checker")
    if not FOLDER.match(str(record.get("bundle", ""))):
        raise ProposeError("the record's bundle is not a plain folder name")
    bundle = json.loads((runs / record["bundle"] / "bundle.json").read_text())
    # The record says "valid", but a file can be edited: check again, with the
    # advisor's own checker, that the answer has its shape and that every
    # quote it shows is really in this bundle.
    problems, dropped = answer.check(record["shown"], bundle)
    if problems or dropped:
        first = (problems or [f"quote {d['item']}: {d['why']}" for d in dropped])[0]
        raise ProposeError(f"the answer fails the advisor's check again: {first}")
    if not pr.ALERT.match(str(bundle.get("alert", ""))):
        raise ProposeError("the bundle's alert name is not a plain name")
    if not WHEN.match(str(bundle.get("collected_at", ""))):
        raise ProposeError("the bundle's time is not a plain UTC time")
    if not MODEL.match(str(record.get("model", ""))):
        raise ProposeError("the record's model name is not a plain name")
    for field in ("model_sha256", "advisor_sha256"):
        if not SHA256.match(str(record.get(field, ""))):
            raise ProposeError(f"the record's {field} is not a SHA-256 hash")
    return record, bundle


def branch_name(alert: str, now: dt.datetime) -> str:
    name = f"oncall/{now:%Y%m%d-%H%M%S}-{alert}"
    if not BRANCH.match(name):
        raise ProposeError(f"not an oncall branch name: {name!r}")
    return name


def _commit(repo: Path, home: Path, verdict: checker.Verdict, alert: str) -> None:
    change = verdict.change
    if verdict.kind == "revert":
        message = (f'Revert "{change["subject"][:150]}"\n\n'
                   f"This reverts commit {change['commit']}.")  # fmt: skip
    else:
        git(repo, ["add", "--", change["file"]], home)
        restores = change["restores"][:150]
        message = (f"oncall: put back one line in {change['file']}\n\n"
                   f"Restores the line taken out by {restores}.")  # fmt: skip
    message += f"\n\nProposed by {BOT_NAME} for {alert}; a person decides."
    identity = {
        "GIT_AUTHOR_NAME": BOT_NAME,
        "GIT_AUTHOR_EMAIL": BOT_EMAIL,
        "GIT_COMMITTER_NAME": BOT_NAME,
        "GIT_COMMITTER_EMAIL": BOT_EMAIL,
    }
    git(repo, ["commit", "--quiet", "--no-verify", "-m", message], home,
        extra_env=identity)  # fmt: skip


def push(repo: Path, home: Path, ref: str, token: github.Token,
         url: str = CLONE_URL) -> None:  # fmt: skip
    """Push HEAD to one oncall/ branch with the bot's token: never forced,
    never anywhere else (GitHub's rules refuse the rest; this refuses first)."""
    if not ref.startswith("refs/heads/") or not BRANCH.match(ref[len("refs/heads/") :]):
        raise ProposeError(f"the bot pushes only oncall/ branches, not {ref!r}")
    push_any_ref(repo, home, ref, token, url)


def push_any_ref(repo: Path, home: Path, ref: str, token: github.Token,
                 url: str = CLONE_URL, check: bool = True):  # fmt: skip
    """No ref check: only for the step 5 proofs (bot/prove.py), which try
    forbidden refs on purpose to show that GitHub refuses them."""
    return git(repo, ["push", "--quiet", "--no-verify", url, f"HEAD:{ref}"], home,
               extra_env=askpass_env(home, token), check=check)  # fmt: skip


def askpass_env(home: Path, token: github.Token) -> dict[str, str]:
    """The askpass script (0700, holds no secret) and the token for git."""
    askpass = home / "askpass.sh"
    if not askpass.exists():
        fd = os.open(askpass, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
        with os.fdopen(fd, "w") as f:
            f.write(ASKPASS)
    return {"GIT_ASKPASS": str(askpass), "BOT_TOKEN": token.value}


def _save(runs: Path, record: dict, result: dict) -> Path:
    folder = runs / record["bundle"] / "bot"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / f"{dt.datetime.now(dt.UTC):%Y%m%dT%H%M%SZ}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(result, f, indent=1)
        f.write("\n")
    return path


def propose(
    record_path: Path,
    runs: Path,
    open_pr: bool = False,
    urlopen: Urlopen = _OPENER.open,
    clone_url: str = CLONE_URL,
    now: dt.datetime | None = None,
) -> dict:
    record, bundle = _load(record_path, runs)
    now = now or dt.datetime.now(dt.UTC)
    with sealed_home() as home:
        repo = home / "statusbr-k8s"
        git(None, ["clone", "--quiet", "--no-tags", "--single-branch", "--branch",
                   "main", "--depth", "50", clone_url, str(repo)], home)  # fmt: skip
        verdict = checker.check(record["shown"], repo, home)
        result = {
            "record": str(record_path),
            "outcome": verdict.outcome,
            "kind": verdict.kind,
            "refusals": verdict.refusals,
            "warnings": verdict.warnings,
            "next_check_note": verdict.next_check_note,
            "change": {k: v for k, v in verdict.change.items() if k != "diff"},
        }
        if verdict.outcome != "pull_request":
            result["opened"] = False
            return result
        _commit(repo, home, verdict, bundle["alert"])
        result["diff"] = git(repo, ["show", "--format=", "--stat", "--patch", "HEAD"],
                             home).stdout  # fmt: skip
        result["branch"] = branch_name(bundle["alert"], now)
        result["title"] = pr.title(bundle["alert"], verdict)
        result["body"], result["redactions"] = pr.body(record, bundle, verdict)
        result["body_sha256"] = hashlib.sha256(result["body"].encode()).hexdigest()
        result["opened"] = False
        if not open_pr:
            return result

        app_id, pem = github.credentials()
        token = github.installation_token(app_id, pem, urlopen=urlopen)
        try:
            push(repo, home, f"refs/heads/{result['branch']}", token)
            made = github.call(
                "POST", f"/repos/{OWNER}/{REPO}/pulls", token.value,
                {"title": result["title"], "head": result["branch"], "base": "main",
                 "body": result["body"], "draft": True,
                 "maintainer_can_modify": False},
                urlopen=urlopen,
            )  # fmt: skip
        finally:
            github.revoke(token, urlopen=urlopen)
        result.update(opened=True, number=made["number"], url=made["html_url"],
                      draft=made.get("draft"))  # fmt: skip
        result["saved"] = str(_save(runs, record, result))
        return result

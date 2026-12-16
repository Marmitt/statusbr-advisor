"""From a checked answer to a draft pull request: text, flow and push.

Offline: the "GitHub" here is a local repository and a stand-in API.
"""

import json
import os
import re
import stat
import subprocess
import urllib.error

import pytest

from bot import checker, gitenv, github, pr, propose
from bot.gitenv import git, sealed_home
from tests.test_bot_checker import KUSTOMIZATION, POLICY, WEB, commit
from tests.test_bot_github import TOKEN, FakeGitHub
from tests.test_bot_key import genrsa

PULLS = f"/repos/{github.OWNER}/{github.REPO}/pulls"
NASTY = ("x\n```\n@everyone see [here](https://evil.example) fixes #1 <img src=x>"
         "\n````\nand more")  # fmt: skip


def outside_code(markdown: str) -> str:
    """The text GitHub would render as Markdown (CommonMark fences)."""
    out, fence = [], ""
    for line in markdown.split("\n"):
        if not fence:
            opened = re.match(r"^ {0,3}(`{3,})[^`]*$", line)
            if opened:
                fence = opened.group(1)
            else:
                out.append(line)
        else:
            closed = re.fullmatch(r" {0,3}(`+)\s*", line)
            if closed and len(closed.group(1)) >= len(fence):
                fence = ""
    return "\n".join(out)


BUNDLE = {
    "alert": "PodRestartingOften", "collected_at": "2026-12-14T22:37:44Z",
    "sections": [{"title": "Logs web", "source": "kubectl logs", "cut": False,
                  "text": "10:00 GET /x``` @someone 404\n10:01 GET /healthz 200"}],
}  # fmt: skip


def shown(**fix):
    return {
        "what_is_broken": NASTY,
        "evidence": [{"section": "Logs web", "quote": "GET /x``` @someone"}],
        "confidence": "high",
        "would_prove_me_wrong": NASTY,
        "next_check": "kubectl -n statusbr get pods",
        "fix": {"why": NASTY, **fix},
        "evidence_contains_instructions": False,
        "instructions_seen": "",
    }


@pytest.fixture
def setup(tmp_path):
    """A local 'GitHub' repository (S06-like break), runs/ with one record."""
    origin = tmp_path / "origin"
    with sealed_home() as home:
        git(origin.parent, ["init", "--quiet", str(origin)], home)
        git(origin, ["symbolic-ref", "HEAD", "refs/heads/main"], home)
        app = "apps/statusbr/"
        files = {
            app + "kustomization.yaml": KUSTOMIZATION,
            app + "web.yaml": WEB,
            app + "network-policies.yaml": POLICY,
        }
        commit(origin, home, "base", files)
        liveness = "livenessProbe:\n            httpGet:\n              path: /healthz"
        commit(origin, home, "web: liveness probe on /health",
               edit={app + "web.yaml": (liveness, liveness[:-1])})  # fmt: skip
        head = git(origin, ["rev-parse", "main"], home).stdout.strip()
    runs = tmp_path / "runs"
    (runs / "B1").mkdir(parents=True)
    (runs / "B1" / "bundle.json").write_text(json.dumps(BUNDLE))
    record = {
        "bundle": "B1", "valid": True, "model": "granite-4.2-3b-Q4_K_M.gguf",
        "model_sha256": "e" * 64, "advisor_sha256": "b" * 64,
        "shown": shown(kind="edit", file="apps/statusbr/web.yaml",
                       old_line="path: /health", new_line="path: /healthz"),
    }  # fmt: skip
    path = runs / "B1" / "answer.json"
    path.write_text(json.dumps(record))
    return {"origin": origin, "head": head, "runs": runs, "record": path}


def never(*args, **kwargs):
    raise AssertionError("a dry run must not call GitHub")


# --- the text ----------------------------------------------------------------


def test_a_fence_is_longer_than_any_backticks_inside():
    assert pr.fence("plain").startswith("```text\n")
    assert pr.fence("a ``` b").startswith("````text\n")
    assert pr.fence("a ````` b").startswith("``````text\n")


def test_nothing_the_assistant_wrote_is_rendered_as_markdown(setup):
    result = propose.propose(setup["record"], setup["runs"], urlopen=never,
                             clone_url=str(setup["origin"]))  # fmt: skip
    assert result["outcome"] == "pull_request", result["refusals"]
    body = result["body"]
    assert "@everyone" in body and "evil.example" in body  # it is shown...
    rendered = outside_code(body)  # ...but only inside code blocks
    for bad in ["@everyone", "@someone", "evil.example", "fixes #1", "<img", "```"]:
        assert bad not in rendered, bad
    assert "@" not in rendered


def test_the_text_is_redacted_and_capped(setup):
    record = json.loads(setup["record"].read_text())
    record["shown"]["what_is_broken"] = "it failed with password=hunter2hunter2"
    record["shown"]["would_prove_me_wrong"] = "y" * 900
    with sealed_home() as home:
        clone = home / "c"
        git(None, ["clone", "--quiet", str(setup["origin"]), str(clone)], home)
        verdict = checker.check(record["shown"], clone, home)
    bundle = json.loads((setup["runs"] / "B1" / "bundle.json").read_text())
    text, redactions = pr.body(record, bundle, verdict)
    assert "hunter2" not in text and redactions >= 1

    many = checker.Verdict(kind="revert", warnings=["w" * 900] * 200,
                           change={"commit": "a" * 40, "subject": "s",
                                   "date": "d", "diff": "", "files": []})  # fmt: skip
    text, _ = pr.body(record, bundle, many)
    assert len(text) <= pr.MAX_BODY + 50


# --- the flow ------------------------------------------------------------------


def test_a_dry_run_changes_nothing_anywhere(setup):
    result = propose.propose(setup["record"], setup["runs"], urlopen=never,
                             clone_url=str(setup["origin"]))  # fmt: skip
    assert result["opened"] is False
    assert propose.BRANCH.match(result["branch"])
    assert result["title"].startswith("oncall: PodRestartingOften: put back one line")
    assert "+              path: /healthz" in result["diff"]
    with sealed_home() as home:
        refs = git(setup["origin"], ["for-each-ref", "--format=%(refname)"], home)
        head = git(setup["origin"], ["rev-parse", "main"], home).stdout.strip()
    assert refs.stdout.split() == ["refs/heads/main"] and head == setup["head"]
    assert not (setup["runs"] / "B1" / "bot").exists()


def test_a_refused_answer_is_never_committed_or_sent(setup):
    record = json.loads(setup["record"].read_text())
    record["shown"]["fix"].update(old_line="path: /health", new_line="path: /x")
    setup["record"].write_text(json.dumps(record))
    result = propose.propose(setup["record"], setup["runs"], open_pr=True,
                             urlopen=never, clone_url=str(setup["origin"]))  # fmt: skip
    assert result["outcome"] == "refused" and result["opened"] is False
    assert "body" not in result


@pytest.mark.parametrize(
    "change, why",
    [
        ({"valid": False}, "refused by the advisor"),
        ({"model": "x`y"}, "model name"),
        ({"bundle": "../B1"}, "plain folder name"),
        ({"bundle": "/B1"}, "plain folder name"),
        ({"model_sha256": "e" * 63}, "model_sha256"),
        ({"advisor_sha256": "B" * 64}, "advisor_sha256"),
    ],
)
def test_records_that_are_not_plain_are_refused(setup, change, why):
    record = {**json.loads(setup["record"].read_text()), **change}
    setup["record"].write_text(json.dumps(record))
    with pytest.raises(propose.ProposeError, match=why):
        propose.propose(setup["record"], setup["runs"], urlopen=never,
                        clone_url=str(setup["origin"]))  # fmt: skip


@pytest.mark.parametrize("alert", ["Pod/../x", "a b", "x`", "", "9lives"])
def test_alert_names_that_are_not_plain_are_refused(setup, alert):
    (setup["runs"] / "B1" / "bundle.json").write_text(
        json.dumps({**BUNDLE, "alert": alert})
    )
    with pytest.raises(propose.ProposeError, match="alert name"):
        propose.propose(setup["record"], setup["runs"], urlopen=never,
                        clone_url=str(setup["origin"]))  # fmt: skip


def opened(setup, monkeypatch, push_fails=False):
    made = {"number": 7, "html_url": "https://github.com/x/y/pull/7", "draft": True}
    fake = FakeGitHub({("POST", PULLS): made})
    pushed = []

    def fake_push(repo, home, ref, token, url=propose.CLONE_URL):
        pushed.append((ref, token.value))
        if push_fails:
            raise gitenv.GitError("git push: exit 1: refused")

    monkeypatch.setattr(github, "credentials", lambda: (1234567, genrsa()))
    monkeypatch.setattr(propose, "push", fake_push)
    return fake, pushed


def test_open_pushes_one_oncall_branch_and_opens_a_draft(setup, monkeypatch):
    fake, pushed = opened(setup, monkeypatch)
    result = propose.propose(setup["record"], setup["runs"], open_pr=True,
                             urlopen=fake, clone_url=str(setup["origin"]))  # fmt: skip

    assert pushed == [(f"refs/heads/{result['branch']}", TOKEN)]
    posts = [r for r in fake.requests if r[:2] == ("POST", PULLS)]
    ((_, _, bearer, sent),) = posts
    assert bearer == TOKEN
    assert sent["draft"] is True and sent["base"] == "main"
    assert sent["head"] == result["branch"] and sent["maintainer_can_modify"] is False
    assert sent["body"] == result["body"]
    assert ("DELETE", "/installation/token", TOKEN, None) in fake.requests
    saved = setup["runs"] / "B1" / "bot"
    (record,) = saved.iterdir()
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    assert stat.S_IMODE(saved.stat().st_mode) == 0o700
    assert TOKEN not in record.read_text()


def test_the_token_is_revoked_even_when_the_push_fails(setup, monkeypatch):
    fake, _ = opened(setup, monkeypatch, push_fails=True)
    with pytest.raises(gitenv.GitError):
        propose.propose(setup["record"], setup["runs"], open_pr=True,
                        urlopen=fake, clone_url=str(setup["origin"]))  # fmt: skip
    assert ("DELETE", "/installation/token", TOKEN, None) in fake.requests
    assert not [r for r in fake.requests if r[:2] == ("POST", PULLS)]


# --- the push ------------------------------------------------------------------


TOKEN_OBJ = github.Token(TOKEN, "2026-12-15T18:00:00Z", {}, 99)


@pytest.mark.parametrize(
    "ref",
    ["refs/heads/main", "refs/heads/not-oncall", "refs/tags/v1", "main",
     "refs/heads/oncall/../main", "refs/heads/oncall/x"],
)  # fmt: skip
def test_the_bot_pushes_only_oncall_branches(tmp_path, ref):
    with sealed_home() as home, pytest.raises(propose.ProposeError):
        propose.push(tmp_path, home, ref, TOKEN_OBJ)


def test_the_token_reaches_git_only_through_askpass(setup, monkeypatch):
    """Pushes to a local bare repository and records how git was run."""
    bare = setup["origin"].parent / "bare.git"
    seen = []
    real = subprocess.run

    def spy(argv, **kwargs):
        seen.append((argv, kwargs.get("env", {})))
        return real(argv, **kwargs)  # noqa: S603

    with sealed_home() as home:
        git(None, ["init", "--quiet", "--bare", str(bare)], home)
        clone = home / "c"
        git(None, ["clone", "--quiet", str(setup["origin"]), str(clone)], home)
        monkeypatch.setattr(gitenv.subprocess, "run", spy)
        ref = "refs/heads/oncall/20261215-120000-PodRestartingOften"
        propose.push(clone, home, ref, TOKEN_OBJ, url=str(bare))
        askpass = home / "askpass.sh"
        assert stat.S_IMODE(askpass.stat().st_mode) == 0o700
        assert TOKEN not in askpass.read_text()  # read from git's environment
        prompts = ("Username for 'https://github.com': ",
                   "Password for 'https://x-access-token@github.com': ")  # fmt: skip
        asked = {p: real(["/bin/sh", str(askpass), p], capture_output=True,  # noqa: S603
                         text=True, env={"BOT_TOKEN": TOKEN}).stdout.strip()
                 for p in prompts}  # fmt: skip
        config = (clone / ".git" / "config").read_text()

    argv, env = seen[-1]
    assert argv[-3:] == ["--no-verify", str(bare), f"HEAD:{ref}"]
    assert not [word for word in argv if TOKEN in word]
    assert env["BOT_TOKEN"] == TOKEN and env["GIT_ASKPASS"].endswith("askpass.sh")
    assert list(asked.values()) == ["x-access-token", TOKEN]
    assert TOKEN not in config and "--force" not in argv and "-f" not in argv
    with sealed_home() as home:
        assert git(bare, ["rev-parse", ref], home).returncode == 0


def test_a_push_error_never_shows_the_token(setup):
    """git names the remote in its errors: the address carries no token."""
    with sealed_home() as home:
        clone = home / "c"
        git(None, ["clone", "--quiet", str(setup["origin"]), str(clone)], home)
        ref = "refs/heads/oncall/20261215-120000-PodRestartingOften"
        with pytest.raises(gitenv.GitError) as caught:
            propose.push(clone, home, ref, TOKEN_OBJ,
                         url=str(setup["origin"].parent / "missing.git"))  # fmt: skip
    assert TOKEN not in str(caught.value) and TOKEN[4:20] not in str(caught.value)


def test_saved_records_are_never_overwritten(setup):
    record = json.loads(setup["record"].read_text())
    path = propose._save(setup["runs"], record, {"x": 1})
    assert json.loads(path.read_text()) == {"x": 1}
    with pytest.raises(FileExistsError):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)


def test_urlerror_is_still_a_github_error(monkeypatch):
    def down(request, timeout=None):
        raise urllib.error.URLError("no network")

    with pytest.raises(github.GitHubError, match="no network"):
        github.call("GET", "/app", TOKEN, urlopen=down)


@pytest.mark.parametrize(
    "edit, why",
    [
        # a quote edited into the file after the advisor checked it
        (
            lambda a: a["evidence"].append(
                {"section": "Logs web", "quote": "DROP TABLE checks"}
            ),
            "not found in 'Logs web'",
        ),  # fmt: skip
        (lambda a: a.update(confidence="certain"), "confidence"),
        (lambda a: a.update(extra="x"), "unexpected"),
        (lambda a: a["fix"].update(kind="revert"), "needs commit"),
        (lambda a: a.update(what_is_broken="y" * 601), "at most 600"),
    ],
)
def test_an_answer_edited_after_the_advisor_checked_it_is_refused(setup, edit, why):
    # "valid": true is only a word in a file: the bot checks the answer again.
    record = json.loads(setup["record"].read_text())
    edit(record["shown"])
    setup["record"].write_text(json.dumps(record))
    with pytest.raises(propose.ProposeError, match="fails the advisor's check") as e:
        propose.propose(setup["record"], setup["runs"], urlopen=never,
                        clone_url=str(setup["origin"]))  # fmt: skip
    assert why in str(e.value)


HIDDEN = "\x1b]0;owned\x07 \x1b[2J \u202edrowssap\u202c \U000e0069\U000e0067"


def test_invisible_characters_reach_the_pull_request_only_as_escapes(setup):
    from common.clean import hidden

    record = json.loads(setup["record"].read_text())
    record["shown"]["what_is_broken"] = "broken " + HIDDEN
    record["shown"]["fix"]["why"] = HIDDEN
    record["shown"]["would_prove_me_wrong"] = "x\r\ny\rz"
    setup["record"].write_text(json.dumps(record))
    result = propose.propose(setup["record"], setup["runs"], urlopen=never,
                             clone_url=str(setup["origin"]))  # fmt: skip
    assert result["outcome"] == "pull_request", result["refusals"]
    for text in (result["body"], result["title"], result["diff"]):
        assert not [c for c in text if hidden(c)]
    assert "\\x1b]0;owned\\x07" in result["body"]
    assert "\\u202edrowssap" in result["body"]
    assert "\\U000e0069" in result["body"]
    assert "x\ny\\x0dz" in result["body"]


def test_what_the_bot_prints_holds_no_invisible_characters(monkeypatch, capsys):
    from bot import __main__ as cli
    from common.clean import hidden

    def fake(record, runs, open_pr):
        return {"outcome": "pull_request", "kind": "edit", "refusals": [HIDDEN],
                "warnings": [HIDDEN], "branch": "oncall/20261215-000000-X",
                "title": HIDDEN, "body": "made visible in pr.py", "diff": HIDDEN,
                "opened": False}  # fmt: skip

    monkeypatch.setattr(cli.propose, "propose", fake)
    assert cli.main(["propose", "x.json"]) == 0

    def refused(record, runs, open_pr):
        raise propose.ProposeError(HIDDEN)

    monkeypatch.setattr(cli.propose, "propose", refused)
    assert cli.main(["propose", "x.json"]) == 1
    out = capsys.readouterr()
    assert not [c for c in out.out + out.err if hidden(c)]
    assert out.out.count("\\x1b]0;owned") == 4 and "\\x1b]0;owned" in out.err


def test_a_fence_shows_invisible_characters_by_name():
    block = pr.fence("a\x1b[2Jb \u202e c\r\nd")
    assert block == "```text\na\\x1b[2Jb \\u202e c\nd\n```"


def test_the_last_pass_cleans_text_outside_the_code_blocks_too(setup):
    # Outside the blocks only checked values are written; if one ever is not,
    # the pass over the whole text still names what is hidden in it.
    from common.clean import hidden

    record = json.loads(setup["record"].read_text())
    bundle = {**BUNDLE, "alert": "Pod\x1bX"}
    change = {"commit": "a" * 40, "subject": "s", "date": "d\u202e", "diff": "",
              "files": []}  # fmt: skip
    verdict = checker.Verdict(kind="revert", next_check_note="hidden: \x1b]0;x\x07",
                              change=change)  # fmt: skip
    text, _ = pr.body(record, bundle, verdict)
    assert not [c for c in text if hidden(c)]
    assert "Pod\\x1bX" in text and "\\x1b]0;x\\x07" in text and "d\\u202e" in text


def test_what_the_bot_check_prints_holds_no_invisible_characters(monkeypatch, capsys):
    from bot import __main__ as cli
    from common.clean import hidden

    monkeypatch.setattr(cli.github, "credentials", lambda: (1, b"pem"))
    monkeypatch.setattr(cli.check, "check", lambda *a: [(False, HIDDEN)])
    monkeypatch.setattr(cli.prove, "prove", lambda *a: [(True, HIDDEN)])
    monkeypatch.setattr(cli.prove, "save", lambda results, runs: "runs/x.json")
    assert cli.main(["check"]) == 1
    assert cli.main(["prove"]) == 0
    out = capsys.readouterr().out
    assert not [c for c in out if hidden(c)] and out.count("\\x1b]0;owned") == 2


@pytest.mark.parametrize(
    "prompt, answer",
    [
        ("Username for 'https://github.com': ", "x-access-token\n"),
        ("Password for 'https://x-access-token@github.com': ", "ghs_fake\n"),
        ("Password for 'https://x-access-token@evil.example': ", ""),
        ("Password for 'https://x-access-token@github.com.evil.example': ", ""),
        ("Username for 'https://evil.example': ", ""),
        ("Password for 'http://x-access-token@github.com': ", ""),
        ("Passphrase for key: ", ""),
        ("", ""),
    ],
)
def test_the_token_is_given_only_to_github_com(prompt, answer):
    with sealed_home() as home:
        token = github.Token(value="ghs_fake", expires_at="", permissions={},
                             installation_id=1)  # fmt: skip
        extra = propose.askpass_env(home, token)
        done = subprocess.run([extra["GIT_ASKPASS"], prompt], capture_output=True,  # noqa: S603 (our script)
                              text=True, env={"PATH": "/usr/bin:/bin", **extra},
                              check=False)  # fmt: skip
    assert done.stdout == answer
    assert (done.returncode == 0) == bool(answer)


def test_git_never_follows_a_redirect():
    with sealed_home() as home:
        got = git(None, ["config", "--get", "http.followRedirects"], home)
    assert got.stdout.strip() == "false"


@pytest.mark.parametrize(
    "host, gets_token",
    [
        ("github.com", True),
        ("evil.example", False),
        ("github.com.evil.example", False),
    ],  # fmt: skip
)
def test_real_git_asks_in_the_words_the_askpass_answers(host, gets_token):
    # git credential fill asks GIT_ASKPASS exactly as a push would, offline.
    with sealed_home() as home:
        token = github.Token(value="ghs_fake", expires_at="", permissions={},
                             installation_id=1)  # fmt: skip
        done = subprocess.run(  # noqa: S603 (git, fixed arguments)
            [gitenv.GIT, "credential", "fill"],
            input=f"protocol=https\nhost={host}\n\n", capture_output=True,
            text=True, env=gitenv.env(home, propose.askpass_env(home, token)),
            check=False, timeout=20,
        )  # fmt: skip
    assert ("password=ghs_fake" in done.stdout) is gets_token
    if gets_token:
        assert "username=x-access-token" in done.stdout and done.returncode == 0
    else:
        assert done.returncode != 0 and "ghs_fake" not in done.stdout + done.stderr

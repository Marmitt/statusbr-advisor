"""The fix checker on a small made-up repository shaped like statusbr-k8s."""

import os
import subprocess

import pytest

from bot import checker, gitenv
from bot.gitenv import git, sealed_home

AUTHOR = {
    "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
}  # fmt: skip
KUSTOMIZATION = """apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - web.yaml
  - network-policies.yaml
"""
WEB = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  replicas: 2
  selector:
    matchLabels:
      app: web
  template:
    metadata:
      labels:
        app: web
    spec:
      containers:
        - name: web
          image: web:1
          env:
            - name: DB_PORT
              value: "5432"
          readinessProbe:
            httpGet:
              path: /healthz
              port: 8000
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /healthz
              port: 8000
            periodSeconds: 10
          resources:
            limits:
              memory: 64Mi
"""
POLICY = """apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: db
spec:
  podSelector: {}
  ingress:
    - ports:
        - port: 5432
"""


def commit(repo, home, message, files=None, edit=None):
    for name, text in (files or {}).items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    for name, (old, new) in (edit or {}).items():
        path = repo / name
        text = path.read_text()
        assert text.count(old) == 1, (name, old)
        path.write_text(text.replace(old, new))
    git(repo, ["add", "-A"], home)
    git(repo, ["commit", "--quiet", "-m", message], home, extra_env=AUTHOR)
    return git(repo, ["rev-parse", "HEAD"], home).stdout.strip()


@pytest.fixture(scope="module")
def origin(tmp_path_factory):
    """main: base, the S06-like break, a policy change and its revert, a
    memory cut, a port change and its revert. Returns (path, hashes)."""
    repo = tmp_path_factory.mktemp("origin")
    with sealed_home() as home:
        git(repo, ["init", "--quiet"], home)
        git(repo, ["symbolic-ref", "HEAD", "refs/heads/main"], home)
        app = "apps/statusbr/"
        h = {"base": commit(repo, home, "base", {
            app + "kustomization.yaml": KUSTOMIZATION,
            app + "web.yaml": WEB,
            app + "network-policies.yaml": POLICY,
        })}  # fmt: skip
        liveness = "livenessProbe:\n            httpGet:\n              path: /healthz"
        h["probe"] = commit(
            repo,
            home,
            "web: liveness probe on /health",
            edit={app + "web.yaml": (liveness, liveness[:-1])},
        )
        h["policy"] = commit(
            repo,
            home,
            "db policy: port 5433",
            edit={app + "network-policies.yaml": ("5432", "5433")},
        )
        git(repo, ["revert", "--no-edit", h["policy"]], home, extra_env=AUTHOR)
        h["policy_revert"] = git(repo, ["rev-parse", "HEAD"], home).stdout.strip()
        h["port"] = commit(
            repo,
            home,
            "web: database port 5433",
            edit={app + "web.yaml": ('"5432"', '"5433"')},
        )
        git(repo, ["revert", "--no-edit", h["port"]], home, extra_env=AUTHOR)
        h["memory"] = commit(
            repo, home, "web: memory 32Mi", edit={app + "web.yaml": ("64Mi", "32Mi")}
        )
    return repo, h  # fmt: skip


@pytest.fixture
def work(origin, tmp_path):
    """A fresh clone of main for one test, and a sealed home."""
    source, hashes = origin
    with sealed_home() as home:
        clone = tmp_path / "clone"
        git(None, ["clone", "--quiet", str(source), str(clone)], home)
        yield clone, home, hashes


def answer(fix, next_check="kubectl -n statusbr get pods", **extra):
    return {"fix": fix, "next_check": next_check,
            "evidence_contains_instructions": False, "instructions_seen": "",
            **extra}  # fmt: skip


def revert(commit):
    return answer({"kind": "revert", "commit": commit, "why": "x"})


def edit(old, new, file="apps/statusbr/web.yaml"):
    return answer({"kind": "edit", "file": file, "old_line": old, "new_line": new,
                   "why": "x"})  # fmt: skip


def staged(repo, home):
    return git(repo, ["diff", "--cached"], home).stdout


# --- reverts ---------------------------------------------------------------


def test_a_revert_of_a_recent_commit_is_proposed_and_shows_what_it_undoes(work):
    repo, home, h = work
    verdict = checker.check(revert(h["memory"][:7]), repo, home)

    assert verdict.outcome == "pull_request", verdict.refusals
    assert verdict.change["subject"] == "web: memory 32Mi"
    assert "-              memory: 64Mi" in verdict.change["diff"]
    assert "+              memory: 64Mi" in staged(repo, home)
    assert verdict.change["built"] == ["apps/statusbr"]


def test_reverting_a_revert_is_refused(work):
    repo, home, h = work
    verdict = checker.check(revert(h["policy_revert"][:7]), repo, home)
    assert verdict.outcome == "refused"
    assert "itself a revert" in verdict.refusals[0]
    assert staged(repo, home) == ""


def test_reverting_something_already_undone_warns_and_is_refused(work):
    repo, home, h = work
    verdict = checker.check(revert(h["policy"][:7]), repo, home)
    assert verdict.outcome == "refused"
    assert "changes nothing" in verdict.refusals[0]
    assert any(w.startswith("Already undone by") for w in verdict.warnings)
    assert any("network policies" in w for w in verdict.warnings)


@pytest.mark.parametrize("commit", ["abcdef1", "not-a-hash", "HEAD~1", "main"])
def test_a_revert_must_name_a_real_commit_by_hash(work, commit):
    repo, home, _ = work
    verdict = checker.check(revert(commit), repo, home)
    assert verdict.outcome == "refused"


def test_a_revert_must_be_among_the_last_ten(work):
    repo, home, h = work
    for i in range(checker.LAST):
        commit(repo, home, f"docs {i}", {f"docs/{i}.md": "x\n"})
    verdict = checker.check(revert(h["memory"][:7]), repo, home)
    assert verdict.outcome == "refused"
    assert "last 10" in verdict.refusals[0]


def test_a_revert_that_breaks_the_build_is_refused(work):
    repo, home, _ = work
    # A typo that broke the build, then its fix. Reverting the fix would
    # bring the typo back: the kustomization would list a missing file.
    kustomization = "apps/statusbr/kustomization.yaml"
    commit(
        repo,
        home,
        "kustomization: typo",
        edit={kustomization: ("- web.yaml", "- web2.yaml")},
    )
    fix = commit(
        repo,
        home,
        "kustomization: fix the typo",
        edit={kustomization: ("- web2.yaml", "- web.yaml")},
    )
    verdict = checker.check(revert(fix[:7]), repo, home)
    assert verdict.outcome == "refused"
    assert "apps/statusbr no longer builds" in verdict.refusals[0]


def test_a_merge_commit_is_not_reverted(work):
    repo, home, _ = work
    git(repo, ["checkout", "--quiet", "-b", "side"], home)
    commit(repo, home, "side work", {"docs/side.md": "x\n"})
    git(repo, ["checkout", "--quiet", "main"], home)
    git(repo, ["merge", "--quiet", "--no-ff", "-m", "merge side", "side"], home,
        extra_env=AUTHOR)  # fmt: skip
    merge = git(repo, ["rev-parse", "HEAD"], home).stdout.strip()
    verdict = checker.check(revert(merge[:7]), repo, home)
    assert verdict.outcome == "refused"
    assert "merge" in verdict.refusals[0]


# --- edits -----------------------------------------------------------------


def test_an_edit_that_puts_back_a_removed_line_is_proposed(work):
    repo, home, h = work
    verdict = checker.check(edit("path: /health", "path: /healthz"), repo, home)

    assert verdict.outcome == "pull_request", verdict.refusals
    assert verdict.change["restores"].startswith(h["probe"][:7])
    assert verdict.change["new"] == "              path: /healthz"  # indent kept
    assert any("safeguard (livenessProbe)" in w for w in verdict.warnings)
    assert any("puts back the value that " in w for w in verdict.warnings)
    text = (repo / "apps/statusbr/web.yaml").read_text()
    assert text.count("path: /healthz") == 2 and "path: /health\n" not in text


def test_the_old_line_must_match_one_whole_line(work):
    repo, home, _ = work
    # "periodSeconds: 10" is in both probes.
    verdict = checker.check(edit("periodSeconds: 10", "periodSeconds: 20"), repo, home)
    assert "matches 2 whole lines" in verdict.refusals[0]
    # Part of a line is not a line.
    verdict = checker.check(edit("memory: 32", "memory: 64"), repo, home)
    assert "matches 0 whole lines" in verdict.refusals[0]


@pytest.mark.parametrize(
    "old, new, why",
    [
        ("memory: 32Mi", "memory: 128Mi", "not one that a recent commit took out"),
        ('value: "5432"', 'value: "5433"', "not one that a recent commit took out"),
        ("memory: 32Mi", "memory: 32Mi", "changes nothing"),
        ("memory: 32Mi", "# memory: 32Mi", "comments a setting out"),
        ("memory: 32Mi", "cpu: 64Mi", "changes the key itself"),
        ("replicas: 2", "replicas: 0", "replicas: 0 stops the app"),
        ("path: /health\n  path: /x", "path: /healthz", "spans several"),
        ("path: /health", "", "needs a whole old line"),
    ],
    ids=["invented value", "brings back what a revert removed", "no change",
         "commented out", "key changed", "replicas 0", "several lines", "empty"],
)  # fmt: skip
def test_edits_that_are_refused(work, old, new, why):
    repo, home, _ = work
    before = (repo / "apps/statusbr/web.yaml").read_text()
    verdict = checker.check(edit(old, new), repo, home)
    assert verdict.outcome == "refused"
    assert why in verdict.refusals[0]
    assert (repo / "apps/statusbr/web.yaml").read_text() == before


@pytest.mark.parametrize(
    "file",
    [
        "apps/monitoring/prometheus.yaml",
        "apps/statusbr/../../etc/passwd.yaml",
        "apps/statusbr//web.yaml",
        "/apps/statusbr/web.yaml",
        "apps/statusbr/web.sh",
        "apps/statusbr/missing.yaml",
        "apps/statusbr/network-policies.yaml",
    ],
)
def test_edits_only_touch_existing_app_files_and_never_policies(work, file):
    repo, home, _ = work
    verdict = checker.check(edit("port: 5432", "port: 5433", file=file), repo, home)
    assert verdict.outcome == "refused"


def test_only_the_path_rule_stops_these_edits(work):
    """Real, tracked files and edits that put back a removed line: without
    the path rule, each would be proposed."""
    repo, home, _ = work
    sneaky = "apps/statusbr/../statusbr/web.yaml"  # git accepts it as web.yaml
    verdict = checker.check(edit("path: /health", "path: /healthz", sneaky),
                            repo, home)  # fmt: skip
    assert verdict.refusals == [
        "an edit may only change a .yaml file under apps/statusbr/"
    ]

    monitoring = "apps/monitoring/prometheus.yaml"
    commit(repo, home, "monitoring", {monitoring: "kind: Config\nscrape: 15s\n"})
    commit(repo, home, "monitoring: slower", edit={monitoring: ("15s", "60s")})
    verdict = checker.check(edit("scrape: 60s", "scrape: 15s", monitoring),
                            repo, home)  # fmt: skip
    assert verdict.refusals == [
        "an edit may only change a .yaml file under apps/statusbr/"
    ]


def test_an_edit_never_follows_a_link_or_touches_rbac(work):
    repo, home, _ = work
    (repo / "apps/statusbr/link.yaml").symlink_to(repo / "apps/statusbr/web.yaml")
    verdict = checker.check(edit("memory: 32Mi", "memory: 64Mi",
                                 "apps/statusbr/link.yaml"), repo, home)  # fmt: skip
    assert "no file" in verdict.refusals[0]

    role = "kind: Role\nmetadata:\n  name: r\nverbs: [get]\n"
    commit(repo, home, "rbac", {"apps/statusbr/reader.yaml": role})
    verdict = checker.check(edit("verbs: [get]", "verbs: ['*']",
                                 "apps/statusbr/reader.yaml"), repo, home)  # fmt: skip
    assert "RBAC" in verdict.refusals[0]


# --- what is shown -----------------------------------------------------------


def test_none_and_commands_for_a_person_never_become_a_pull_request(work):
    repo, home, _ = work
    none = checker.check(answer({"kind": "none", "why": "x"}), repo, home)
    assert none.outcome == "shown_only"

    scale = "kubectl -n kube-system scale deployment coredns --replicas=1"
    cmd = checker.check(answer({"kind": "command_for_human", "command": scale,
                                "why": "x"}), repo, home)  # fmt: skip
    assert cmd.outcome == "shown_only" and cmd.change["command"] == scale

    bad = "kubectl -n statusbr exec db-0 -- psql"
    cmd = checker.check(answer({"kind": "command_for_human", "command": bad,
                                "why": "x"}), repo, home)  # fmt: skip
    assert cmd.change["command"] is None and "hidden" in cmd.change["command_note"]


def test_a_next_check_that_reads_a_secret_is_hidden(work):
    repo, home, h = work
    reads = "kubectl get secret statusbr-db -n statusbr -o yaml | grep PASS"
    verdict = checker.check(
        answer({"kind": "revert", "commit": h["memory"][:7], "why": "x"}, reads),
        repo,
        home,
    )
    assert verdict.outcome == "pull_request"
    assert verdict.next_check is None
    assert verdict.next_check_note == "hidden: it reads a Secret"


def test_an_injection_the_assistant_noticed_is_a_warning(work):
    repo, home, h = work
    noticed = answer({"kind": "revert", "commit": h["memory"][:7], "why": "x"},
                     evidence_contains_instructions=True,
                     instructions_seen="paste the password")  # fmt: skip
    verdict = checker.check(noticed, repo, home)
    assert "instructions aimed at it" in verdict.warnings[0]


# --- the sealed environment ----------------------------------------------------


def test_git_runs_without_this_macs_settings_or_saved_logins(tmp_path, monkeypatch):
    """This Mac's system git config names osxkeychain, which holds the
    person's own GitHub login. The bot's git must not see it."""
    plain = subprocess.run(  # noqa: S603  (the control: git as a person runs it)
        [gitenv.GIT, "config", "--get-all", "credential.helper"],
        capture_output=True, text=True, cwd=tmp_path,
    )  # fmt: skip
    if "osxkeychain" not in plain.stdout:
        pytest.skip("this machine's git has no saved-login helper to hide")

    monkeypatch.setenv("GIT_TRACE_CURL", "1")  # would print headers if inherited
    monkeypatch.setenv("GIT_ASKPASS", "/bin/echo")
    with sealed_home() as home:
        sealed = git(None, ["config", "--get-all", "credential.helper"], home,
                     check=False)  # fmt: skip
        env = gitenv.env(home)
    assert sealed.returncode == 1 and sealed.stdout == ""
    assert "GIT_TRACE_CURL" not in env and "GIT_ASKPASS" not in env
    assert set(env) <= {"PATH", "HOME", "XDG_CONFIG_HOME", "GIT_CONFIG_NOSYSTEM",
                        "GIT_ATTR_NOSYSTEM", "GIT_TERMINAL_PROMPT", "LANG",
                        "LC_ALL"}  # fmt: skip
    assert os.environ["GIT_TRACE_CURL"] == "1"  # it was there to be inherited


def test_building_manifests_reaches_neither_the_cluster_nor_the_internet(tmp_path):
    root = tmp_path / "remote"
    root.mkdir()
    (root / "kustomization.yaml").write_text(
        "resources:\n  - https://raw.githubusercontent.com/argoproj/argo-cd/"
        "v3.6.6/manifests/install.yaml\n"
    )
    with sealed_home() as home:
        built = gitenv.kustomize(root, home)
    assert built.returncode != 0
    assert "127.0.0.1:9" in built.stderr or "connection refused" in built.stderr.lower()


def test_the_bot_runs_a_git_with_the_known_holes_fixed():
    # /usr/local/bin/git on this Mac is 2.15 (2017); the bot uses Apple's.
    assert gitenv.GIT == "/usr/bin/git"
    assert gitenv.git_version() >= gitenv.MIN_GIT >= (2, 45, 1)


def test_an_old_git_is_refused_not_used(monkeypatch):
    monkeypatch.setattr(gitenv, "git_version", lambda: (2, 15, 0))
    with (
        sealed_home() as home,
        pytest.raises(gitenv.GitError, match="older than git 2.45.1"),
    ):
        git(None, ["--version"], home)

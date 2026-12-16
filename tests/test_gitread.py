"""Read-only git: hashes only, no programs run from the repository's settings."""

import re
import subprocess

import pytest

from oncall.gitread import Git
from oncall.kube import Refused, Unavailable


def git(repo, *args):
    # Fixed argument lists, in a temporary folder.
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)  # noqa: S603, S607


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "statusbr-k8s"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.invalid")
    (repo / "docs").mkdir()
    (repo / "docs" / "runbooks.md").write_text("# Runbooks\n")
    (repo / "web.yaml").write_text("replicas: 1\n")
    git(repo, "add", "docs", "web.yaml")
    git(repo, "commit", "-q", "-m", "First")
    (repo / "web.yaml").write_text("replicas: 2\n")
    git(repo, "commit", "-q", "-am", "Two web replicas")
    return repo


def test_recent_lists_commits_and_files(repo):
    out = Git(repo).recent()
    assert "Two web replicas" in out
    assert "web.yaml" in out
    # UTC, like the repo docs: git 2.15 writes +00:00, git 2.50 writes Z
    assert re.search(r"T\d\d:\d\d:\d\d(Z|\+00:00) ", out)


def test_show_gives_the_diff_of_one_commit(repo):
    g = Git(repo)
    out = g.show(g.head())
    assert "-replicas: 1" in out
    assert "+replicas: 2" in out


@pytest.mark.parametrize(
    "revision",
    ["--output=/tmp/oncall-pwned", "-p", "HEAD", "main", "abc", "ABCDEF1", "a1b2c3d e"],
)
def test_only_commit_hashes_are_shown(repo, revision):
    with pytest.raises(Refused):
        Git(repo).show(revision)


def test_an_unknown_hash_is_unavailable(repo):
    with pytest.raises(Unavailable):
        Git(repo).show("0" * 40)


def test_the_repositorys_settings_cannot_run_a_program(repo, tmp_path):
    textconv, external = tmp_path / "textconv-ran", tmp_path / "external-ran"
    git(repo, "config", "diff.evil.textconv", f"touch {textconv}; cat")
    git(repo, "config", "diff.external", f"sh -c 'touch {external}'")
    (repo / ".gitattributes").write_text("*.yaml diff=evil\n")
    (repo / "web.yaml").write_text("replicas: 3\n")
    git(repo, "add", ".gitattributes", "web.yaml")
    git(repo, "commit", "-q", "-m", "Three")
    g = Git(repo)
    assert "+replicas: 3" in g.show(g.head())
    g.recent()
    assert g.file_at_head("web.yaml") == "replicas: 3\n"  # the bytes, not a filter's
    assert not textconv.exists()
    assert not external.exists()


def test_files_at_head_are_plain_paths(repo):
    g = Git(repo)
    assert g.file_at_head("docs/runbooks.md") == "# Runbooks\n"
    for path in ("../secret", "/etc/passwd", "-p", "docs/../x", "a b"):
        with pytest.raises(Refused):
            g.file_at_head(path)

"""The offline check must fail on bad changes, not only pass on good ones."""

import shutil
import subprocess

import pytest

from harness import offline

pytestmark = pytest.mark.skipif(
    not shutil.which("kubectl") or not shutil.which("git"),
    reason="needs kubectl and git",
)

KUSTOMIZATION = "resources:\n  - config.yaml\n"
CONFIG = """\
apiVersion: v1
kind: ConfigMap
metadata:
  name: example # a comment
data:
  port: "5432"
  host: db
"""


def git(repo, *args):
    # A fixed git command in a temporary folder made by the test itself.
    subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],  # noqa: S607
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path):
    """A tiny statusbr-k8s look-alike with one committed app."""
    app = tmp_path / "apps" / "statusbr"
    app.mkdir(parents=True)
    (app / "kustomization.yaml").write_text(KUSTOMIZATION)
    (app / "config.yaml").write_text(CONFIG)
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "start")
    return tmp_path


def scn(*steps):
    return {"steps": [{"action": "commit", "file": "apps/statusbr/config.yaml", **s}
                      for s in steps]}  # fmt: skip


def test_a_real_change_passes(repo):
    assert offline.check(scn({"find": '"5432"', "replace": '"5433"'}), repo) == []


def test_text_found_twice_is_refused(repo):
    found = offline.check(scn({"find": "a", "replace": "b"}), repo)
    assert found and "times, expected 1" in found[0]


def test_text_not_found_is_refused(repo):
    found = offline.check(scn({"find": "port: 9999", "replace": "x"}), repo)
    assert found and "appears 0 times" in found[0]


def test_a_change_that_breaks_the_build_is_refused(repo):
    found = offline.check(scn({"find": "kind: ConfigMap", "replace": "kind: ["}), repo)
    assert found and "kustomize build failed" in found[0]


def test_a_change_that_does_nothing_is_refused(repo):
    found = offline.check(scn({"find": "# a comment", "replace": "# other"}), repo)
    assert found and "changes nothing" in found[0]


def test_no_effect_is_proven_both_ways(repo):
    comment = {"find": "# a comment", "replace": "# other", "no_effect": True}
    assert offline.check(scn(comment), repo) == []
    lie = {"find": "host: db", "replace": "host: postgres", "no_effect": True}
    found = offline.check(scn(lie), repo)
    assert found and "marked no_effect but changes" in found[0]


def test_commits_apply_in_order(repo):
    first = {"find": '"5432"', "replace": '"5433"'}
    second = {"find": '"5433"', "replace": '"5434"'}  # only exists after the first
    assert offline.check(scn(first, second), repo) == []


def test_only_the_committed_version_counts(repo):
    # An uncommitted edit in the working copy is ignored: scenarios are checked
    # against what Argo CD would deploy, which is what is committed.
    (repo / "apps" / "statusbr" / "config.yaml").write_text(CONFIG.replace("db", "x"))
    assert offline.check(scn({"find": "host: db", "replace": "host: y"}), repo) == []

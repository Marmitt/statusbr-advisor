"""The offline check: every scenario's commits apply cleanly and still build.

It works on a temporary copy of statusbr-k8s's committed HEAD and builds it
with `kubectl kustomize`, which needs no cluster. Nothing is pushed, nothing
touches the cluster. Run it before every live break: a change that no longer
matches the manifests (someone edited them since) is caught here, not halfway
through an outage.
"""

import io
import subprocess  # noqa: S404  (fixed commands, never a shell)
import tarfile
import tempfile
from pathlib import Path


class CheckError(Exception):
    pass


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    # A list of arguments, never a shell string: nothing in a scenario can
    # turn into a second command.
    return subprocess.run(argv, capture_output=True)  # noqa: S603


def head_file(repo: Path, path: str) -> str:
    """A file as committed at HEAD in the given repo."""
    result = _run(["git", "-C", str(repo), "show", f"HEAD:{path}"])
    if result.returncode:
        raise CheckError(f"cannot read {path} at HEAD of {repo}")
    return result.stdout.decode()


def export_apps(repo: Path, dest: Path) -> None:
    """Copy apps/ as committed at HEAD (not the working copy) into dest."""
    result = _run(["git", "-C", str(repo), "archive", "HEAD", "apps"])
    if result.returncode:
        raise CheckError(f"git archive failed in {repo}: {result.stderr.decode()}")
    with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
        archive.extractall(dest, filter="data")


def apply(root: Path, step: dict) -> None:
    path = root / step["file"]
    text = path.read_text()
    count = text.count(step["find"])
    if count != 1:
        raise CheckError(
            f"{step['file']}: the text to change appears {count} times, expected 1"
        )
    path.write_text(text.replace(step["find"], step["replace"]))


def build(root: Path) -> str:
    result = _run(["kubectl", "kustomize", str(root / "apps" / "statusbr")])
    if result.returncode:
        raise CheckError(f"kustomize build failed: {result.stderr.decode().strip()}")
    return result.stdout.decode()


def check(scn: dict, repo: Path) -> list[str]:
    """Problems with one scenario's commits; an empty list means they are fine.

    After each commit the app is built again. A commit marked no_effect (the
    red herring) must change nothing in the built manifests; any other commit
    must change something, or the scenario breaks nothing.
    """
    commits = [s for s in scn["steps"] if s.get("action") == "commit"]
    if not commits:
        return []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        try:
            export_apps(repo, root)
            before = build(root)
            for n, step in enumerate(commits, start=1):
                apply(root, step)
                after = build(root)
                if step.get("no_effect") and after != before:
                    return [f"commit {n} is marked no_effect but changes the build"]
                if not step.get("no_effect") and after == before:
                    return [f"commit {n} changes nothing in the built manifests"]
                before = after
        except CheckError as e:
            return [str(e)]
    return []

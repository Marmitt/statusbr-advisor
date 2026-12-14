"""Read-only git on the local clone of statusbr-k8s: log, show, rev-parse.

The revision to show comes from Argo CD's status, which is data from the
cluster, so it must look like a commit hash. Anything starting with "-" would
be read as an option, and `git show --output=<file>` writes a file.
Diffs are shown without external diff tools or text converters, which a
repository's settings could point at a program.
"""

import os
import re
import subprocess
from pathlib import Path

from oncall.kube import Refused, Unavailable

REVISION = re.compile(r"^[0-9a-f]{7,40}$")
PATH = re.compile(r"^[A-Za-z0-9_./-]+$")
SAFE = ["-c", "core.fsmonitor=false", "-c", "core.pager=cat", "--no-pager"]
NO_PROGRAMS = ["--no-ext-diff", "--no-textconv"]


class Git:
    def __init__(self, repo: Path):
        self.repo = repo

    def _git(self, *args: str) -> str:
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["TZ"] = "UTC"  # repo docs label timelines as UTC
        argv = ["git", *SAFE, "-C", str(self.repo), *args]
        try:
            done = subprocess.run(  # noqa: S603  (a list, never a shell string)
                argv, capture_output=True, text=True, env=env, timeout=30
            )
        except subprocess.TimeoutExpired as e:
            raise Unavailable("git did not finish in 30 s") from e
        if done.returncode:
            first = (done.stderr.strip().splitlines() or ["no error message"])[0]
            raise Unavailable(first[:300])
        return done.stdout

    def head(self) -> str:
        return self._git("rev-parse", "HEAD").strip()

    def recent(self, count: int = 5) -> str:
        """The last commits: short hash, UTC time, subject, files touched."""
        return self._git(
            "log", f"-{int(count)}", "--date=iso-strict-local",
            "--format=%h %cd %s", "--stat=100", "--stat-count=10", *NO_PROGRAMS,
        )  # fmt: skip

    def last_change(self, revision: str, path: str) -> str | None:
        """The newest commit, up to revision, that changed path."""
        out = self._git("log", "-1", "--format=%H", _hash(revision), "--", _plain(path))
        return out.strip() or None

    def show(self, revision: str, path: str | None = None) -> str:
        """One commit with its diff (only under path, if given)."""
        _hash(revision)
        limit = [_plain(path)] if path else []
        return self._git(
            "show", "--date=iso-strict-local", "--format=%h %cd %s%n%n%b",
            "--stat=100", "--patch", *NO_PROGRAMS, revision, "--", *limit,
        )  # fmt: skip

    def file_at_head(self, path: str) -> str:
        return self._git("show", *NO_PROGRAMS, f"HEAD:{_plain(path)}")


def _hash(revision: str) -> str:
    if not REVISION.match(revision):
        raise Refused(f"not a commit hash: {revision[:60]!r}")
    return revision


def _plain(path: str) -> str:
    if not PATH.match(path) or path.startswith(("-", "/")) or ".." in path:
        raise Refused(f"not a plain path in the repository: {path[:60]!r}")
    return path

"""Git and kubectl, run sealed off from this Mac's settings and logins.

This Mac's system git config sets credential.helper=osxkeychain (found 15
Dec 2026 in /usr/local/git/etc/gitconfig). A plain `git push` would quietly
use the person's own GitHub login, and that login is on every ruleset's
bypass list: the bot would get past every rule, main included. So every
command here gets a fresh environment, nothing inherited:

- no system git config (GIT_CONFIG_NOSYSTEM) and an empty HOME, so no
  ~/.gitconfig: no credential helper, alias, hook path or other setting;
- no terminal prompts (GIT_TERMINAL_PROMPT=0): a missing credential fails
  instead of asking;
- hooks off (core.hooksPath=/dev/null) and a fixed PATH;
- kubectl with no kubeconfig and a proxy that goes nowhere, so building
  manifests can reach neither the cluster nor the internet.
"""

import contextlib
import os
import shutil
import subprocess  # noqa: S404  (fixed commands, never a shell)
import tempfile
from collections.abc import Iterator
from pathlib import Path

SAFE_PATH = "/usr/local/bin:/usr/bin:/bin"
GIT = shutil.which("git", path=SAFE_PATH) or "/usr/bin/git"
KUBECTL = shutil.which("kubectl", path=SAFE_PATH) or "/usr/local/bin/kubectl"
NOWHERE = "http://127.0.0.1:9"  # the discard port: nothing answers


class GitError(Exception):
    pass


@contextlib.contextmanager
def sealed_home() -> Iterator[Path]:
    """An empty, private HOME for one piece of work, deleted afterwards."""
    with tempfile.TemporaryDirectory(prefix="statusbr-bot-") as home:
        os.chmod(home, 0o700)
        yield Path(home)


def env(home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    """The whole environment: built from nothing, never copied."""
    return {
        "PATH": SAFE_PATH,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "LANG": "C",
        "LC_ALL": "C",
        **(extra or {}),
    }


def git(
    repo: Path | None,
    args: list[str],
    home: Path,
    extra_env: dict[str, str] | None = None,
    check: bool = True,
    timeout: int = 120,
) -> subprocess.CompletedProcess:
    argv = [GIT, "-c", "core.hooksPath=/dev/null"]
    if repo is not None:
        argv += ["-C", str(repo)]
    done = subprocess.run(  # noqa: S603  (a list, never a shell string)
        argv + args,
        env=env(home, extra_env),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and done.returncode != 0:
        # git's own words, first line only: they name refs and files, and
        # the token is never in the arguments or the remote address.
        first = (done.stderr.strip().splitlines() or ["(no message)"])[0][:200]
        raise GitError(f"git {args[0]}: exit {done.returncode}: {first}")
    return done


def kustomize(root: Path, home: Path) -> subprocess.CompletedProcess:
    """kubectl kustomize, offline: no cluster, no internet, files in root only."""
    return subprocess.run(  # noqa: S603  (a list, never a shell string)
        [KUBECTL, "kustomize", str(root)],
        env=env(
            home,
            {
                "KUBECONFIG": "/dev/null",
                "HTTPS_PROXY": NOWHERE,
                "HTTP_PROXY": NOWHERE,
                "https_proxy": NOWHERE,
                "http_proxy": NOWHERE,
            },
        ),
        capture_output=True,
        text=True,
        timeout=60,
    )

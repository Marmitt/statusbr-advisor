"""The GitHub App's private key in the macOS Keychain.

The key never appears on a command line, where `ps` would show it to every
program on the Mac: `security -i` reads its command from a pipe instead, so
`ps` shows only "security -i". It is stored base64-encoded, one line with
no quotes needed, and read back only into memory.

What the Keychain does and does not do: it keeps the key encrypted, out of
the project folder, out of git and out of any file a backup or a sync could
copy. It does not stop a program running as this user from reading it
through `security`. That is accepted: the real lock is what the key can do
(the App's permissions and the ruleset on main), and a key that leaks is
replaced (notes/security.md).
"""

import base64
import re
import subprocess  # noqa: S404  (fixed commands, never a shell)
from collections.abc import Callable

SECURITY = "/usr/bin/security"
SERVICE = "statusbr-advisor-bot"
ACCOUNT = "github-app-private-key"

# The names go into the line that `security -i` parses: only plain words,
# so nothing in them can add a flag or end the command early.
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
NOT_FOUND = 44  # what `security` returns when there is no such item
ALREADY_THERE = 45
# `security -i` reads at most 4,096 bytes per line, newline included. A
# longer line is not refused: the first 4,096 bytes run as one command (a
# cut-off key is stored) and the rest runs as another, whose error message
# repeats that piece of the key. Measured on this Mac, 15 Dec 2026. A
# 2048-bit key, GitHub's size, makes a line of about 2,400 bytes.
MAX_LINE = 4096

Run = Callable[..., subprocess.CompletedProcess]


class KeychainError(Exception):
    pass


def _run(argv: list[str], stdin: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603  (a list, never a shell string)
        argv, input=stdin, capture_output=True, timeout=30
    )


def _check(service: str, account: str) -> None:
    for name in (service, account):
        if not NAME.match(name):
            raise KeychainError(f"not a plain name: {name!r}")


def exists(service: str = SERVICE, account: str = ACCOUNT, run: Run = _run) -> bool:
    _check(service, account)
    # Without -w, `security` prints only the item's attributes, never the
    # secret; they are captured and thrown away.
    done = run([SECURITY, "find-generic-password", "-a", account, "-s", service])
    if done.returncode == NOT_FOUND:
        return False
    if done.returncode != 0:
        raise KeychainError(f"security find-generic-password: exit {done.returncode}")
    return True


def store(
    secret: bytes,
    service: str = SERVICE,
    account: str = ACCOUNT,
    replace: bool = False,
    run: Run = _run,
) -> None:
    _check(service, account)
    value = base64.b64encode(secret).decode("ascii")
    update = " -U" if replace else ""
    line = f"add-generic-password -a {account} -s {service}{update} -w {value}\n"
    if len(line) > MAX_LINE:
        raise KeychainError(
            f"too long for `security -i` ({len(line)} bytes, limit {MAX_LINE}); "
            "nothing was stored"
        )
    done = run([SECURITY, "-i"], stdin=line.encode("ascii"))
    if done.returncode == ALREADY_THERE:
        raise KeychainError(f"an item {service}/{account} is already there")
    if done.returncode != 0:
        # Only the exit code: `security` can repeat part of its input in an
        # error (see MAX_LINE), so its messages are never shown.
        raise KeychainError(f"security add-generic-password: exit {done.returncode}")


def load(service: str = SERVICE, account: str = ACCOUNT, run: Run = _run) -> bytes:
    _check(service, account)
    done = run([SECURITY, "find-generic-password", "-a", account, "-s", service, "-w"])
    if done.returncode == NOT_FOUND:
        raise KeychainError(f"no Keychain item {service}/{account}")
    if done.returncode != 0:
        raise KeychainError(f"security find-generic-password: exit {done.returncode}")
    try:
        return base64.b64decode(done.stdout.strip(), validate=True)
    except ValueError:
        raise KeychainError("the Keychain item is not base64") from None


def delete(service: str = SERVICE, account: str = ACCOUNT, run: Run = _run) -> None:
    _check(service, account)
    done = run([SECURITY, "delete-generic-password", "-a", account, "-s", service])
    if done.returncode not in (0, NOT_FOUND):
        raise KeychainError(f"security delete-generic-password: exit {done.returncode}")

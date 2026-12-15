"""Talks to GitHub as the App: a 9-minute signed login, then a 1-hour token.

- The login (a JWT) is signed by openssl. The key reaches it on a pipe of
  its own (/dev/fd/N) and the text to sign on stdin, so the key is never on
  a command line or in a file.
- Each token is narrowed when it is made, to one repository and two
  permissions, checked when it arrives (broader means refused and revoked),
  kept only in memory, and revoked when the work is done.
- Requests go only to api.github.com and never follow a redirect: Python's
  urllib would carry the Authorization header to wherever a redirect
  points.
- GitHub's certificate is checked against the list macOS ships
  (/etc/ssl/cert.pem, Apple's, updated with the system). This Python, from
  python.org, has no list of its own; its usual fix downloads one.
- Error messages carry the HTTP status and GitHub's own message, never a
  header.
"""

import base64
import json
import os
import re
import ssl
import subprocess  # noqa: S404  (fixed commands, never a shell)
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bot import keychain
from bot.key import OPENSSL

API = "https://api.github.com"
OWNER = "Marmitt"
REPO = "statusbr-k8s"
USER_AGENT = "statusbr-advisor-bot"
SETTINGS = Path.home() / ".config" / "statusbr-advisor" / "bot.json"

# What each token is asked for, and the most it may come back with
# (GitHub adds metadata read to every token).
WANTED = {"contents": "write", "pull_requests": "write"}
ALLOWED = {**WANTED, "metadata": "read"}

PATH = re.compile(r"^/[A-Za-z0-9._/-]*$")

Urlopen = Callable[..., Any]


class GitHubError(Exception):
    pass


@dataclass(frozen=True)
class Token:
    """An installation token. Its value never shows in a print or a log."""

    value: str = field(repr=False)
    expires_at: str
    permissions: dict
    installation_id: int


# --- settings -------------------------------------------------------------


def save_app_id(app_id: str, path: Path = SETTINGS) -> None:
    """The App ID: not a secret (an identifier), kept outside the repo anyway."""
    if not re.fullmatch(r"[1-9][0-9]{0,11}", app_id):
        raise GitHubError(f"an App ID is a number: {app_id!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"app_id": int(app_id)}, f)
        f.write("\n")
    path.chmod(0o600)


def load_app_id(path: Path = SETTINGS) -> int:
    try:
        app_id = json.loads(path.read_text())["app_id"]
    except FileNotFoundError:
        raise GitHubError(
            f"no App ID yet: python3 -m bot set-app-id N ({path})"
        ) from None
    if not isinstance(app_id, int) or app_id <= 0:
        raise GitHubError(f"not an App ID in {path}")
    return app_id


# --- the signed login ------------------------------------------------------


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def sign(data: bytes, pem: bytes) -> bytes:
    """RS256: an RSA signature over SHA-256, made by openssl."""
    read_end, write_end = os.pipe()
    try:
        # 1.7 KB fits a pipe's buffer, so this write cannot block.
        written = os.write(write_end, pem)
    finally:
        os.close(write_end)
    try:
        if written != len(pem):
            raise GitHubError("could not hand the key to openssl")
        done = subprocess.run(  # noqa: S603  (fixed arguments)
            [OPENSSL, "dgst", "-sha256", "-sign", f"/dev/fd/{read_end}"],
            input=data,
            capture_output=True,
            pass_fds=(read_end,),
            timeout=30,
        )
    finally:
        os.close(read_end)
    if done.returncode != 0 or len(done.stdout) not in (256, 384, 512):
        raise GitHubError("openssl could not sign with the stored key")
    return done.stdout


def make_jwt(app_id: int, pem: bytes, now: float | None = None) -> str:
    """GitHub's App login: valid from a minute ago (clocks drift) for 9 more.

    GitHub refuses one that lasts over 10 minutes.
    """
    now = int(time.time() if now is None else now)
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {"iat": now - 60, "exp": now + 540, "iss": str(app_id)}
    text = ".".join(
        _b64url(json.dumps(part, separators=(",", ":")).encode())
        for part in (header, payload)
    )
    return text + "." + _b64url(sign(text.encode("ascii"), pem))


# --- requests --------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Returning None makes urllib raise the 3xx as an error, unfollowed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


CA_FILE = "/etc/ssl/cert.pem"
# create_default_context: certificate and host name both checked.
_CONTEXT = ssl.create_default_context(cafile=CA_FILE)
_OPENER = urllib.request.build_opener(
    _NoRedirect, urllib.request.HTTPSHandler(context=_CONTEXT)
)


def call(
    method: str,
    path: str,
    bearer: str,
    body: dict | None = None,
    urlopen: Urlopen = _OPENER.open,
) -> Any:
    if not PATH.match(path) or "//" in path or ".." in path:
        raise GitHubError(f"not a plain API path: {path!r}")
    request = urllib.request.Request(  # noqa: S310  (fixed https host, checked path)
        API + path,
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {bearer}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read()
    except urllib.error.HTTPError as e:
        raise GitHubError(f"{method} {path}: HTTP {e.code}: {_message(e)}") from None
    except urllib.error.URLError as e:
        raise GitHubError(f"{method} {path}: {e.reason}") from None
    return json.loads(raw) if raw else None


def _message(error: urllib.error.HTTPError) -> str:
    """GitHub's "message" field only, cut short."""
    try:
        text = json.loads(error.read() or b"{}").get("message", "")
    except (ValueError, AttributeError, OSError):
        text = ""
    return str(text or error.reason)[:200]


# --- tokens ----------------------------------------------------------------


def installation_token(
    app_id: int, pem: bytes, urlopen: Urlopen = _OPENER.open
) -> Token:
    login = make_jwt(app_id, pem)
    installed = call(
        "GET", f"/repos/{OWNER}/{REPO}/installation", login, urlopen=urlopen
    )
    got = call(
        "POST",
        f"/app/installations/{int(installed['id'])}/access_tokens",
        login,
        {"repositories": [REPO], "permissions": WANTED},
        urlopen=urlopen,
    )
    token = Token(got["token"], got["expires_at"], got["permissions"], installed["id"])
    broader = {k: v for k, v in token.permissions.items() if ALLOWED.get(k) != v}
    repos = [r.get("name") for r in got.get("repositories", [])]
    if broader or repos != [REPO] or got.get("repository_selection") != "selected":
        revoke(token, urlopen=urlopen)
        raise GitHubError(
            f"token broader than asked (revoked): permissions {broader}, "
            f"repositories {repos}"
        )
    return token


def revoke(token: Token, urlopen: Urlopen = _OPENER.open) -> None:
    call("DELETE", "/installation/token", token.value, urlopen=urlopen)


def credentials() -> tuple[int, bytes]:
    """The App ID and the key, the key read from the Keychain into memory."""
    return load_app_id(), keychain.load()

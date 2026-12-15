"""Moves the App's private key from the downloaded .pem into the Keychain.

One command, so the key spends as little time as possible as a file:
check that the file is a private key, store it, read it back and compare,
then delete the file. Nothing here prints the key. What it prints instead
is the key's fingerprint, the one GitHub shows under "Private keys" on the
App's page, so a person can check the right key went in without seeing it.
"""

import base64
import hashlib
import stat
from pathlib import Path

from bot import keychain
from bot.keychain import Run, _run

OPENSSL = "/usr/bin/openssl"
MAX_BYTES = 16_384  # a 4096-bit key is about 3.3 KB
BEGINS = (b"-----BEGIN RSA PRIVATE KEY-----", b"-----BEGIN PRIVATE KEY-----")
ENDS = (b"-----END RSA PRIVATE KEY-----", b"-----END PRIVATE KEY-----")


class KeyFileError(Exception):
    pass


def read_pem(path: Path) -> bytes:
    """The file's bytes, if it is a plain, small, unencrypted private key file.

    Error messages name the problem, never the content.
    """
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise KeyFileError(f"no such file: {path}") from None
    if stat.S_ISLNK(info.st_mode):
        raise KeyFileError(f"a link, not the downloaded file: {path}")
    if not stat.S_ISREG(info.st_mode):
        raise KeyFileError(f"not a regular file: {path}")
    if info.st_size > MAX_BYTES:
        raise KeyFileError(f"too big for a private key ({info.st_size} bytes): {path}")
    data = path.read_bytes()
    body = data.strip()
    if not (body.startswith(BEGINS) and body.endswith(ENDS)):
        raise KeyFileError(f"does not look like a private key: {path}")
    if b"ENCRYPTED" in body:
        # GitHub's keys are not encrypted; an encrypted one would make
        # openssl ask for a passphrase on the terminal.
        raise KeyFileError(f"an encrypted key, not GitHub's download: {path}")
    return data


def fingerprint(pem: bytes, run: Run = _run) -> str:
    """GitHub's fingerprint: SHA-256 of the public key, in base64.

    Same result as GitHub's documented check,
    `openssl rsa -in KEY -pubout -outform DER | openssl sha256 -binary |
    openssl base64`, with the key given on a pipe instead of a path.
    """
    done = run([OPENSSL, "rsa", "-pubout", "-outform", "DER"], stdin=pem)
    if done.returncode != 0 or not done.stdout:
        raise KeyFileError("openssl could not read it as an RSA private key")
    digest = hashlib.sha256(done.stdout).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii")


def import_key(
    path: Path,
    service: str = keychain.SERVICE,
    account: str = keychain.ACCOUNT,
    replace: bool = False,
    run: Run = _run,
) -> str:
    """Stores the key, checks it, deletes the file; returns the fingerprint.

    The file is deleted only after the Keychain copy reads back identical.
    """
    pem = read_pem(path)
    printed = fingerprint(pem, run=run)
    if not replace and keychain.exists(service, account, run=run):
        raise KeyFileError(
            f"a key is already stored as {service}/{account}; to replace it "
            "(a new key from GitHub), run again with --replace"
        )
    keychain.store(pem, service, account, replace=replace, run=run)
    back = keychain.load(service, account, run=run)
    if hashlib.sha256(back).digest() != hashlib.sha256(pem).digest():
        raise KeyFileError(
            "the Keychain copy differs from the file; the file was kept. "
            f"Check the item {service}/{account} in Keychain Access."
        )
    # A plain delete. On an SSD, overwriting first would not reliably erase
    # the old blocks, so it would only look safer.
    path.unlink()
    return printed


def stored_fingerprint(
    service: str = keychain.SERVICE, account: str = keychain.ACCOUNT, run: Run = _run
) -> str:
    """The stored key's fingerprint, to compare with the App's page."""
    return fingerprint(keychain.load(service, account, run=run), run=run)

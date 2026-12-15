"""The real macOS Keychain, with throwaway keys under a test name.

Run with: BOT_KEYCHAIN_LIVE=1 .venv/bin/pytest tests/test_bot_keychain_live.py
It never touches the bot's own item, and deletes its test item at the end.
"""

import os
import subprocess

import pytest

from bot import key, keychain
from tests.test_bot_key import github_fingerprint, write

pytestmark = pytest.mark.skipif(
    os.environ.get("BOT_KEYCHAIN_LIVE") != "1",
    reason="uses the real Keychain: BOT_KEYCHAIN_LIVE=1",
)
SERVICE = "statusbr-advisor-selftest"
assert SERVICE != keychain.SERVICE


@pytest.fixture
def clean():
    keychain.delete(SERVICE, keychain.ACCOUNT)
    yield
    keychain.delete(SERVICE, keychain.ACCOUNT)
    assert not keychain.exists(SERVICE, keychain.ACCOUNT)


def test_round_trip_through_the_real_keychain(tmp_path, clean):
    argv = [key.OPENSSL, "genrsa", "2048"]  # GitHub's size
    pem = subprocess.run(argv, capture_output=True, check=True).stdout  # noqa: S603
    path = write(tmp_path, pem)
    expected = github_fingerprint(path)

    printed = key.import_key(path, service=SERVICE)

    assert printed == expected
    assert not path.exists()
    assert keychain.load(SERVICE, keychain.ACCOUNT) == pem
    assert key.stored_fingerprint(service=SERVICE) == expected

    # A second import without --replace is refused and leaves the item alone.
    again = write(tmp_path, pem)
    with pytest.raises(key.KeyFileError, match="--replace"):
        key.import_key(again, service=SERVICE)
    assert again.exists()


def test_the_line_limit_is_real_and_the_guard_stops_before_it(clean):
    """MAX_LINE is the real limit: just under it, stored whole; over it, refused."""
    prefix = f"add-generic-password -a {keychain.ACCOUNT} -s {SERVICE} -w "
    # base64 of n bytes is 4 * ceil(n / 3) characters: the largest secret
    # whose line fits exactly in MAX_LINE.
    room = keychain.MAX_LINE - len(prefix) - 1
    fits = b"x" * (room // 4 * 3)
    keychain.store(fits, SERVICE, keychain.ACCOUNT)
    assert keychain.load(SERVICE, keychain.ACCOUNT) == fits

    keychain.delete(SERVICE, keychain.ACCOUNT)
    with pytest.raises(keychain.KeychainError, match="nothing was stored"):
        keychain.store(fits + b"xxx", SERVICE, keychain.ACCOUNT)
    assert not keychain.exists(SERVICE, keychain.ACCOUNT)

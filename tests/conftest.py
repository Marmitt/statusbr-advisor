"""Shared test guard: no test may read the bot's real key.

Found 15 Dec 2026 while breaking a lock on purpose: with propose's dry-run
check removed, a test process went on to read the bot's real private key
from the Keychain (into memory only, never printed). A broken lock must
fail a test, never reach a real credential. The live Keychain test uses
its own test item (statusbr-advisor-selftest), which stays allowed.
"""

import pytest

from bot import keychain

_real_load = keychain.load


def _guarded_load(service=keychain.SERVICE, account=keychain.ACCOUNT, run=None):
    # A stand-in runner (a test's fake Keychain) is fine; the real one,
    # given or by default, may not open the bot's own item.
    real = run is None or run is keychain._run
    if real and service == keychain.SERVICE:
        raise AssertionError("a test tried to read the bot's real key")
    return _real_load(service, account, run=keychain._run if run is None else run)


@pytest.fixture(autouse=True)
def _no_real_bot_key(monkeypatch):
    monkeypatch.setattr(keychain, "load", _guarded_load)

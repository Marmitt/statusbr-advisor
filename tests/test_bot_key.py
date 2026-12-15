"""Moving the App's key into the Keychain, with a stand-in Keychain.

The key is a throwaway made by openssl for the test. The real Keychain is
tried in tests/test_bot_keychain_live.py.
"""

import base64
import shlex
import subprocess

import pytest

from bot import key, keychain
from bot.__main__ import main


def genrsa():
    argv = [key.OPENSSL, "genrsa", "2048"]
    return subprocess.run(argv, capture_output=True, check=True, timeout=60).stdout  # noqa: S603


@pytest.fixture(scope="session")
def throwaway_pem():
    return genrsa()


class FakeKeychain:
    """Answers like /usr/bin/security; runs openssl for real; logs every argv."""

    def __init__(self, add_fails=None, corrupt=False):
        self.items = {}
        self.argvs = []
        self.add_fails = add_fails
        self.corrupt = corrupt

    def __call__(self, argv, stdin=None):
        self.argvs.append(list(argv))
        if argv[0] == key.OPENSSL:
            return keychain._run(argv, stdin=stdin)
        assert argv[0] == keychain.SECURITY
        if argv[1:] == ["-i"]:
            words = shlex.split(stdin.decode())
            assert words[0] == "add-generic-password"
            item = (words[words.index("-s") + 1], words[words.index("-a") + 1])
            value = words[words.index("-w") + 1]
            if self.add_fails:
                # exit 1, as the real `security -i` did when it echoed a piece
                return self._done(1, stderr=self.add_fails.replace("VALUE", value))
            if item in self.items and "-U" not in words:
                return self._done(45, stderr="already exists")
            if self.corrupt:
                value = base64.b64encode(b"something else").decode()
            self.items[item] = value
            return self._done(0)
        item = (argv[argv.index("-s") + 1], argv[argv.index("-a") + 1])
        if item not in self.items:
            return self._done(keychain.NOT_FOUND)
        if argv[1] == "delete-generic-password":
            del self.items[item]
            return self._done(0)
        secret = self.items[item] + "\n" if "-w" in argv else ""
        return self._done(0, stdout=secret)

    @staticmethod
    def _done(code, stdout="", stderr=""):
        return subprocess.CompletedProcess([], code, stdout.encode(), stderr.encode())


def write(tmp_path, data, name="bot.private-key.pem"):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def github_fingerprint(path):
    """GitHub's documented command, word for word, run on a file."""
    cmd = (
        f"openssl rsa -in {shlex.quote(str(path))} -pubout -outform DER 2>/dev/null"
        " | openssl sha256 -binary | openssl base64"
    )
    done = subprocess.run(  # noqa: S603  (a fixed test command)
        ["/bin/bash", "-c", cmd], capture_output=True, text=True, check=True
    )
    return "SHA256:" + done.stdout.strip()


def test_import_stores_checks_deletes_and_matches_githubs_fingerprint(
    tmp_path, throwaway_pem
):
    path = write(tmp_path, throwaway_pem)
    expected = github_fingerprint(path)
    fake = FakeKeychain()

    printed = key.import_key(path, run=fake)

    assert printed == expected
    assert not path.exists()
    stored = fake.items[(keychain.SERVICE, keychain.ACCOUNT)]
    assert base64.b64decode(stored) == throwaway_pem
    assert key.stored_fingerprint(run=fake) == expected


def test_the_key_is_never_on_a_command_line(tmp_path, throwaway_pem):
    fake = FakeKeychain()
    key.import_key(write(tmp_path, throwaway_pem), run=fake)
    key.stored_fingerprint(run=fake)

    value = base64.b64encode(throwaway_pem).decode()
    secret_line = throwaway_pem.decode().splitlines()[1]  # a line of the key itself
    every_word = [word for argv in fake.argvs for word in argv]
    assert ["-i"] in [argv[1:] for argv in fake.argvs]  # the key went by pipe
    assert not [w for w in every_word if value[:40] in w or secret_line in w]


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda p, pem: p.mkdir(), id="a folder"),
        pytest.param(lambda p, pem: p.write_bytes(b"x" * 20_000), id="too big"),
        pytest.param(lambda p, pem: p.write_bytes(b"hello\n"), id="not a key"),
        pytest.param(
            lambda p, pem: p.write_bytes(
                b"-----BEGIN RSA PRIVATE KEY-----\nbm90IGEga2V5\n"
                b"-----END RSA PRIVATE KEY-----\n"
            ),
            id="right shape, not a key",
        ),
    ],
)
def test_refuses_what_is_not_the_downloaded_key(tmp_path, throwaway_pem, make):
    path = tmp_path / "bot.private-key.pem"
    make(path, throwaway_pem)
    fake = FakeKeychain()

    with pytest.raises(key.KeyFileError):
        key.import_key(path, run=fake)

    assert fake.items == {}
    assert path.exists()


def test_refuses_an_encrypted_key_before_openssl_can_ask_for_a_passphrase(tmp_path):
    # openssl would wait for a passphrase on the terminal: the check must come
    # first, so openssl never runs.
    argv = [key.OPENSSL, "genrsa", "-aes128", "-passout", "pass:throwaway", "2048"]
    encrypted = subprocess.run(argv, capture_output=True, check=True).stdout  # noqa: S603
    assert b"ENCRYPTED" in encrypted
    path = write(tmp_path, encrypted)
    fake = FakeKeychain()

    with pytest.raises(key.KeyFileError, match="encrypted"):
        key.import_key(path, run=fake)

    assert fake.argvs == []
    assert path.exists()


def test_refuses_a_link(tmp_path, throwaway_pem):
    real = write(tmp_path, throwaway_pem, "real.pem")
    link = tmp_path / "link.pem"
    link.symlink_to(real)
    fake = FakeKeychain()

    with pytest.raises(key.KeyFileError, match="a link"):
        key.import_key(link, run=fake)

    assert fake.items == {}
    assert real.exists() and link.is_symlink()


def test_refuses_to_overwrite_a_stored_key_unless_asked(tmp_path, throwaway_pem):
    fake = FakeKeychain()
    key.import_key(write(tmp_path, throwaway_pem), run=fake)
    old = dict(fake.items)
    new = genrsa()
    path = write(tmp_path, new)

    with pytest.raises(key.KeyFileError, match="--replace"):
        key.import_key(path, run=fake)
    assert fake.items == old and path.exists()

    key.import_key(path, replace=True, run=fake)
    assert base64.b64decode(fake.items[(keychain.SERVICE, keychain.ACCOUNT)]) == new
    assert not path.exists()


def test_keeps_the_file_if_the_copy_differs(tmp_path, throwaway_pem):
    path = write(tmp_path, throwaway_pem)

    with pytest.raises(key.KeyFileError, match="file was kept"):
        key.import_key(path, run=FakeKeychain(corrupt=True))

    assert path.read_bytes() == throwaway_pem


def test_an_error_message_never_carries_any_piece_of_the_key(tmp_path, throwaway_pem):
    # `security` can repeat a piece of its input in an error (bot/keychain.py,
    # MAX_LINE). This stand-in repeats all of it.
    path = write(tmp_path, throwaway_pem)
    fake = FakeKeychain(add_fails="unknown command VALUE")

    with pytest.raises(keychain.KeychainError) as caught:
        key.import_key(path, run=fake)

    value = base64.b64encode(throwaway_pem).decode()
    message = str(caught.value)
    pieces = {value[i : i + 16] for i in range(len(value) - 15)}
    assert not [p for p in pieces if p in message]
    assert path.exists()


def test_a_line_too_long_for_security_is_refused_before_it_runs(tmp_path):
    # 4096-bit: about 4,300 bytes as one line, over the 4,096 that
    # `security -i` reads before cutting the line in two.
    argv = [key.OPENSSL, "genrsa", "4096"]
    pem = subprocess.run(argv, capture_output=True, check=True).stdout  # noqa: S603
    path = write(tmp_path, pem)
    fake = FakeKeychain()

    with pytest.raises(keychain.KeychainError, match="nothing was stored"):
        key.import_key(path, run=fake)

    assert ["-i"] not in [argv[1:] for argv in fake.argvs]
    assert fake.items == {}
    assert path.exists()


@pytest.mark.parametrize(
    "service, account",
    [
        ("statusbr-advisor-bot -A", keychain.ACCOUNT),  # -A: any app may read it
        (keychain.SERVICE, "x\nadd-generic-password -a y -s z -w w"),
        (keychain.SERVICE, '"quoted"'),
        ("", keychain.ACCOUNT),
    ],
)
def test_names_cannot_change_the_keychain_command(service, account, throwaway_pem):
    fake = FakeKeychain()
    with pytest.raises(keychain.KeychainError, match="not a plain name"):
        keychain.store(throwaway_pem, service, account, run=fake)
    assert fake.argvs == []


def test_cli_prints_the_fingerprint_and_never_the_key(tmp_path, throwaway_pem, capsys):
    fake = FakeKeychain()
    path = write(tmp_path, throwaway_pem)
    expected = github_fingerprint(path)

    assert main(["import-key", str(path)], run=fake) == 0
    assert main(["fingerprint"], run=fake) == 0
    assert main(["import-key", str(path)], run=fake) == 1  # the file is gone now

    out = capsys.readouterr()
    shown = out.out + out.err
    assert shown.count(expected) == 2
    assert "Refused: no such file" in out.err
    lines = throwaway_pem.decode().splitlines()[1:-1]
    value = base64.b64encode(throwaway_pem).decode()
    assert not [line for line in lines if line in shown]
    assert value[:40] not in shown

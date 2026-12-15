"""The model server's locks, tested with fakes: nothing really starts.

llama-server can run shell commands for a model (--tools), open a tunnel
(--connect), and by default answers any web page (CORS *). These tests try
each way in and expect a refusal.
"""

import hashlib
import stat

import pytest

from advisor import server


def test_the_server_command_is_locked_down(tmp_path):
    args = server.argv(tmp_path / "m.gguf", 51234, tmp_path / "key")
    joined = " ".join(args)
    for needed in ("--host 127.0.0.1", "--offline", "--no-webui", "--no-slots",
                   "--api-key-file", f"--cors-origins {server.NOWHERE}",
                   '{"enable_thinking": false}'):  # fmt: skip
        assert needed in joined
    assert not [a for a in args if a in server.FORBIDDEN]


@pytest.mark.parametrize(
    "extra",
    [
        ["--tools", "all"],
        ["--connect"],
        ["--host", "0.0.0.0"],  # noqa: S104  (tried, must be refused)
        ["--api-key", "k"],
        ["-hf", "someone/model"],
        ["--webui"],
        ["--slots"],
        ["--ui-mcp-proxy"],
        ["--tools=exec_shell_command"],
    ],  # fmt: skip
)
def test_every_dangerous_flag_is_refused(extra):
    with pytest.raises(server.Refused, match="forbidden"):
        server.check_args(["llama-server", *extra])


def test_the_environment_carries_nothing_that_could_switch_a_feature_on(monkeypatch):
    monkeypatch.setenv("LLAMA_ARG_TOOLS", "all")
    monkeypatch.setenv("LLAMA_ARG_HOST", "0.0.0.0")  # noqa: S104  (must not reach it)
    monkeypatch.setenv("HF_TOKEN", "hf_x")
    assert set(server.clean_env()) == {"PATH"}


def test_only_the_approved_model_file_is_used(tmp_path):
    model = tmp_path / "m.gguf"
    model.write_bytes(b"weights")
    server.verify_model(model, hashlib.sha256(b"weights").hexdigest())
    model.write_bytes(b"weights, swapped")
    with pytest.raises(server.Refused, match="not the approved file"):
        server.verify_model(model, hashlib.sha256(b"weights").hexdigest())


class FakeProcess:
    pid = 4242

    def __init__(self):
        self.stopped = False

    def poll(self):
        return None

    def terminate(self):
        self.stopped = True

    def wait(self, timeout=None):
        return 0


@pytest.fixture
def fake(monkeypatch, tmp_path):
    model = tmp_path / "m.gguf"
    model.write_bytes(b"w")
    monkeypatch.setattr(server, "verify_model", lambda path: None)
    state = {"process": FakeProcess(), "argv": None, "env": None,
             "listen": None, "unkeyed": 401}  # fmt: skip

    def popen(argv, env, stdout, stderr):
        state["argv"], state["env"] = argv, env
        return state["process"]

    def get(url, key, timeout=5):
        return 200 if key else state["unkeyed"]

    monkeypatch.setattr(server, "_get", get)
    monkeypatch.setattr(
        server, "listening",
        lambda pid: state["listen"] or {f"127.0.0.1:{state['argv'][6]}"},
    )  # fmt: skip
    state["run"] = lambda: server.running(model, popen=popen)
    return state


def test_a_good_start_yields_a_keyed_local_server_and_cleans_up(fake):
    with fake["run"]() as (base, key):
        key_file = fake["argv"][fake["argv"].index("--api-key-file") + 1]
        assert base.startswith("http://127.0.0.1:")
        assert key not in fake["argv"]
        assert stat.S_IMODE(__import__("os").stat(key_file).st_mode) == 0o600
    assert fake["process"].stopped
    assert not __import__("pathlib").Path(key_file).exists()


def test_a_server_listening_beyond_this_mac_is_refused_and_stopped(fake):
    fake["listen"] = {"*:8080", "127.0.0.1:1"}
    with pytest.raises(server.Refused, match="listens on"), fake["run"]():
        pass
    assert fake["process"].stopped


def test_a_server_that_answers_without_its_key_is_refused(fake):
    fake["unkeyed"] = 200
    with pytest.raises(server.Refused, match="without its key"), fake["run"]():
        pass
    assert fake["process"].stopped


def test_no_model_no_start(tmp_path):
    with (
        pytest.raises(server.Refused, match="no model"),
        server.running(tmp_path / "x"),
    ):
        pass

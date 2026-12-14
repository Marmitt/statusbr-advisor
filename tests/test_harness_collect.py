"""The admin side of a collection: what it refuses, what the collector inherits."""

import contextlib
import socket
from pathlib import Path

import pytest

from harness import collect as hc
from harness.live import Harness, Refused


def test_a_busy_port_is_refused_before_anything_happens(monkeypatch):
    def must_not_run(*args, **kwargs):
        raise AssertionError("nothing may run when a port is busy")

    monkeypatch.setattr(Harness, "_prepare_clone", must_not_run)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        with pytest.raises(Refused, match="already in use"):
            hc.collect("StatusPageDown", Path("/nonexistent"), ports=(port,))


class FakeForward:
    def __init__(self):
        self.stopped = False

    def poll(self):
        return None

    def terminate(self):
        self.stopped = True

    def wait(self, timeout=None):
        return 0


def test_the_collector_gets_the_reader_file_and_no_admin_settings(
    monkeypatch, tmp_path
):
    reader_file = tmp_path / "kubeconfig.json"

    @contextlib.contextmanager
    def fake_reader(shell):
        yield reader_file

    monkeypatch.setattr(hc.reader, "reader_kubeconfig", fake_reader)
    monkeypatch.setattr(Harness, "_prepare_clone", lambda self: None)
    up = {"now": False}
    monkeypatch.setattr(hc, "listening", lambda port: up["now"])
    forward = FakeForward()

    def popen(argv, **kwargs):
        assert "--address" in argv and argv[argv.index("--address") + 1] == "127.0.0.1"
        up["now"] = True
        return forward

    seen = {}

    def run(argv, cwd, env):
        seen.update(argv=argv, env=env)

        class Done:
            returncode = 0

        return Done()

    env = {"PATH": "/usr/bin", "HOME": "/home/x", "KUBECONFIG": "/home/x/.kube/config",
           "GITHUB_TOKEN": "x", "AWS_PROFILE": "admin"}  # fmt: skip
    assert hc.collect("StatusPageDown", tmp_path, popen=popen, run=run, env=env) == 0
    assert set(seen["env"]) == {"PATH", "HOME"}
    argv = seen["argv"]
    assert argv[argv.index("--kubeconfig") + 1] == str(reader_file)
    assert forward.stopped, "the port-forward must be closed afterwards"


def test_the_port_forward_is_closed_even_when_the_collector_fails(
    monkeypatch, tmp_path
):
    @contextlib.contextmanager
    def fake_reader(shell):
        yield tmp_path / "kubeconfig.json"

    monkeypatch.setattr(hc.reader, "reader_kubeconfig", fake_reader)
    monkeypatch.setattr(Harness, "_prepare_clone", lambda self: None)
    up = {"now": False}
    monkeypatch.setattr(hc, "listening", lambda port: up["now"])
    forward = FakeForward()

    def popen(argv, **kwargs):
        up["now"] = True
        return forward

    def run(argv, cwd, env):
        raise RuntimeError("the collector crashed")

    with pytest.raises(RuntimeError):
        hc.collect("StatusPageDown", tmp_path, popen=popen, run=run, env={})
    assert forward.stopped


def test_live_commands_keep_the_mac_awake_for_their_whole_life(monkeypatch):
    from harness import __main__ as cli

    started = []
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/bin/caffeinate")
    cli.keep_awake(popen=lambda argv: started.append(argv), pid=4242)
    assert started == [["caffeinate", "-i", "-w", "4242"]]

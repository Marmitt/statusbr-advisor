"""The HTTP helper, tried against a real server on 127.0.0.1 (this Mac only)."""

import inspect
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from oncall import web
from oncall.kube import Refused, Unavailable
from oncall.web import Web


class Handler(BaseHTTPRequestHandler):
    seen: list[tuple[str, str]] = []

    def _answer(self):
        Handler.seen.append((self.command, self.path))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/target")
            self.end_headers()
            return
        status = 500 if self.path == "/broken" else 200
        body = b"x" * 10_000 if self.path == "/big" else b"hello"
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_DELETE = _answer

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    Handler.seen = []
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield ("http", "127.0.0.1", httpd.server_address[1])
    httpd.shutdown()
    httpd.server_close()


def url(origin, path):
    return f"{web.base(origin)}{path}"


def test_a_get_returns_status_and_body(server):
    assert Web({server}).get(url(server, "/ok")) == (200, "hello")
    assert Handler.seen == [("GET", "/ok")]


def test_an_error_status_is_an_answer_not_a_crash(server):
    assert Web({server}).get(url(server, "/broken"))[0] == 500


def test_redirects_are_not_followed(server):
    status, _ = Web({server}).get(url(server, "/redirect"))
    assert status == 302
    assert ("GET", "/target") not in Handler.seen


def test_the_body_is_capped(server):
    _, body = Web({server}).get(url(server, "/big"), max_bytes=100)
    assert len(body) == 100


def test_proxy_settings_are_ignored(server, monkeypatch):
    # A proxy would see every request; port 9 (discard) would also fail it.
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    assert Web({server}).get(url(server, "/ok"))[0] == 200


def test_there_is_no_way_to_send_anything_but_get():
    assert list(inspect.signature(Web.get).parameters) == ["self", "url", "max_bytes"]
    source = inspect.getsource(web)
    for word in ('"POST"', '"PUT"', '"DELETE"', '"PATCH"', "data="):
        assert word not in source


@pytest.mark.parametrize(
    "address",
    [
        "http://localhost:8080.evil.example/",
        "http://localhost:8080@evil.example/",
        "http://user:pw@localhost:8080/",
        "https://localhost:8080/",
        "http://127.0.0.1:8080/",  # the page is allowed as localhost only
        "http://localhost:9093/api/v2/silences",  # Alertmanager: 127.0.0.1 only
        "http://[::1]:9090/",
        "http://localhost:99999/",
        "http://example.com/",
        "file:///etc/passwd",
        "ftp://localhost:8080/",
    ],
)
def test_addresses_outside_the_list_are_refused(address):
    with pytest.raises(Refused):
        Web().get(address)


def test_the_real_list_is_this_mac_only():
    for scheme, host, _ in web.ALLOWED:
        assert scheme == "http"
        assert host in {"localhost", "127.0.0.1"}


def test_nothing_listening_becomes_unavailable():
    with socket.socket() as s:  # find a port nobody listens on
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    origin = ("http", "127.0.0.1", port)
    with pytest.raises(Unavailable):
        Web({origin}, timeout=2).get(url(origin, "/"))

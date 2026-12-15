"""Start the local model server for one diagnosis, locked down; stop it after.

llama.cpp 1.1.1's llama-server can do far more than this project allows
(read in its --help on 14 Dec 2026, before the first run):
- `--tools`: built-in agent tools, among them exec_shell_command, read_file
  and write_file (off by default);
- `--connect`: a peer-to-peer tunnel to the server (off by default);
- an MCP proxy that reaches internet servers (off by default);
- a chat web page and a /slots page (ON by default);
- CORS open to every origin, `*` (ON by default): any web page in the
  browser could send it requests and read the answers, evidence included;
- every setting can also come from a LLAMA_ARG_* environment variable.

So it is never started by hand. This module starts it for one run with an
exact argument list (a test refuses every flag above), an environment holding
only PATH, 127.0.0.1 on a free port, --offline, no web page, no /slots, CORS
limited to an origin nothing serves, and a random key per run in a 0600 file.
Before anything is sent, it checks what the process really listens on.
"""

import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# Pinned by checksum (approved 14 Dec 2026): IBM's own GGUF build, repository
# commit c40945d, Apache 2.0.
MODEL = Path.home() / "Models" / "granite-4.2-3b" / "granite-4.2-3b-Q4_K_M.gguf"
MODEL_SHA256 = "e0406663965846ae22a403456eb826ccce5f450840491f71952f18a7cb78e7d5"
MODEL_SOURCE = (
    "https://huggingface.co/ibm-granite/granite-4.2-3b-GGUF/resolve/"
    "c40945d71cd90f249a56985e8155551a9188dc30/granite-4.2-3b-Q4_K_M.gguf"
)
SERVER = "/opt/homebrew/bin/llama-server"  # Homebrew llama.cpp 1.1.1, pinned
HOST = "127.0.0.1"
CONTEXT = 16384  # bundle (<= 32,000 bytes, ~9k tokens) + prompt + answer
NOWHERE = "http://127.0.0.1:9"  # the only CORS origin allowed: nothing serves it
FORBIDDEN = (
    "--tools", "--connect", "--connect-code", "--ui-mcp-proxy",
    "--webui-mcp-proxy", "--ui-mcp-proxy-allow-private-urls", "-hf", "-hfr",
    "--hf-repo", "--hf-file", "-hff", "--hf-token", "-hft", "--props",
    "--metrics", "--slot-save-path", "--path", "--api-key", "--webui", "--ui",
    "--slots", "0.0.0.0", "::",  # noqa: S104  (refused, never used)
)  # fmt: skip


class Refused(Exception):
    """The advisor will not start the server this way."""


def verify_model(path: Path = MODEL, want: str = MODEL_SHA256) -> None:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    if digest.hexdigest() != want:
        raise Refused(f"{path.name} is not the approved file (SHA-256 differs)")


def free_port() -> int:
    with socket.socket() as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


def argv(model: Path, port: int, key_file: Path) -> list[str]:
    args = [
        SERVER, "-m", str(model), "--host", HOST, "--port", str(port),
        "--offline", "--no-webui", "--no-slots",
        "--api-key-file", str(key_file),  # never --api-key: argv is public
        "--cors-origins", NOWHERE,
        "-c", str(CONTEXT), "-np", "1",
        # One answer, no hidden reasoning first: predictable time per incident.
        "--chat-template-kwargs", json.dumps({"enable_thinking": False}),
    ]  # fmt: skip
    check_args(args)
    return args


def check_args(args: list[str]) -> None:
    bad = [a for a in args if a in FORBIDDEN or a.split("=")[0] in FORBIDDEN]
    if bad:
        raise Refused(f"forbidden server arguments: {bad}")


def clean_env() -> dict[str, str]:
    """PATH only: no LLAMA_ARG_* can switch a feature on, no token leaks in."""
    return {"PATH": "/opt/homebrew/bin:/usr/bin:/bin"}


def listening(pid: int) -> set[str]:
    """The TCP addresses the process listens on, as lsof reports them."""
    done = subprocess.run(  # noqa: S603  (fixed arguments)
        ["/usr/sbin/lsof", "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"],
        capture_output=True, text=True, timeout=10,
    )  # fmt: skip
    return {line[1:] for line in done.stdout.splitlines() if line.startswith("n")}


def _get(url: str, key: str | None, timeout: float = 5) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    request = urllib.request.Request(url, headers=headers, method="GET")  # noqa: S310
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as e:
        return e.code


def _get_or_none(url: str, key: str | None) -> int | None:
    try:
        return _get(url, key)
    except (urllib.error.URLError, OSError):
        return None  # not listening yet


@contextmanager
def running(model: Path = MODEL, popen=subprocess.Popen) -> Iterator[tuple[str, str]]:
    """Yield (base URL, key) of a verified, locked-down server; stop it after."""
    if not model.exists():
        raise Refused(f"no model at {model}")
    verify_model(model)
    folder = Path(tempfile.mkdtemp(prefix="advisor-"))  # 0700
    key = secrets.token_urlsafe(32)
    key_file = folder / "key"
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key + "\n")
    port = free_port()
    base = f"http://{HOST}:{port}"
    log = open(folder / "server.log", "w")  # noqa: SIM115  (closed below)
    process = popen(argv(model, port, key_file), env=clean_env(),
                    stdout=log, stderr=subprocess.STDOUT)  # fmt: skip
    try:
        deadline = time.monotonic() + 120  # loading 2.2 GB takes a while
        while _get_or_none(f"{base}/health", key) != 200:
            if process.poll() is not None or time.monotonic() > deadline:
                log.flush()
                tail = (folder / "server.log").read_text()[-600:]
                raise Refused(f"the model server did not start; its log ends:\n{tail}")
            time.sleep(0.5)
        addresses = listening(process.pid)
        if addresses != {f"{HOST}:{port}"}:
            raise Refused(f"the server listens on {sorted(addresses)}, not only {HOST}")
        if _get(f"{base}/v1/models", None) != 401:
            raise Refused("the server answers without its key")
        yield base, key
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
        log.close()
        shutil.rmtree(folder, ignore_errors=True)

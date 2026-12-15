"""Phase 2 (decision 3): one saved bundle in, one checked answer saved.

The model sees only the bundle. It has no tools: the request carries no tool
list, and the server is started without any (advisor/server.py). Its output
is parsed and validated as untrusted text, and everything is kept in the
git-ignored runs/ folder: the prompt's hash, the raw answer, the problems.
"""

import hashlib
import json
import os
import subprocess
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from advisor import answer as ans
from advisor import prompt, server

# IBM's recommendation for Granite 4.2 (model card): temperature 1.0, top_p
# 0.95, at most 2048 new tokens without thinking. Kept as the vendor says;
# the evaluation runs each bundle 3 times to show the spread.
SETTINGS = {"temperature": 1.0, "top_p": 0.95, "max_tokens": 2048}
DOCKER_VM = "/Applications/Docker.app/Contents/MacOS/com.docker.virtualization"


class Refused(Exception):
    """The advisor will not diagnose this way."""


def docker_running() -> bool:
    done = subprocess.run(["/usr/bin/pgrep", "-q", "-f", DOCKER_VM])  # noqa: S603
    return done.returncode == 0


def code_sha256() -> str:
    """One hash of the advisor's own source: the evaluation's answers must all
    say the same one, as every bundle says collector commit 4aaaa66."""
    h = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        h.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return h.hexdigest()


def request_body(system: str, user: str, schema: dict) -> dict:
    """No tools, no tool choice: the model can only answer, in the schema's
    grammar."""
    return {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "answer", "schema": schema, "strict": True},
        },
        **SETTINGS,
    }


def ask(
    base: str, key: str, system: str, user: str, schema: dict, timeout: float = 900
) -> dict:
    """One chat request to the local server; JSON shape enforced."""
    body = request_body(system, user, schema)
    if not base.startswith(f"http://{server.HOST}:"):
        raise Refused(f"the model server must be local, not {base}")
    request = urllib.request.Request(  # noqa: S310  (checked just above)
        f"{base}/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        return json.load(response)


def run(
    bundle_dir: Path, ask=ask, running=server.running, docker=docker_running
) -> Path:
    bundle = json.loads((bundle_dir / "bundle.json").read_text())
    if not bundle.get("valid", False):
        raise Refused("this bundle is marked invalid (the Mac slept): collect again")
    if docker():
        raise Refused("Docker is running: quit it first (8 GB: the model and the "
                      "cluster do not fit together, decision 3)")  # fmt: skip
    system, user, nonce = prompt.build(bundle)
    schema = ans.schema_for(bundle)
    with running() as (base, key):
        started = time.monotonic()
        reply = ask(base, key, system, user, schema)
        seconds = round(time.monotonic() - started, 1)
    raw = reply["choices"][0]["message"].get("content") or ""
    parsed, problems = ans.parse(raw)
    dropped = []
    if parsed is not None:
        problems, dropped = ans.check(parsed, bundle)
    valid = parsed is not None and not problems
    record = {
        "format": 3,
        "bundle": bundle_dir.name,
        "advisor_sha256": code_sha256(),
        "asked_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model": server.MODEL.name,
        "model_sha256": server.MODEL_SHA256,
        "settings": SETTINGS,
        "prompt_sha256": hashlib.sha256((system + user).encode()).hexdigest(),
        "nonce": nonce,
        "seconds": seconds,
        "usage": reply.get("usage"),
        "timings": reply.get("timings"),
        "raw": raw,
        "answer": parsed,
        "valid": valid,
        "problems": problems,
        "dropped": dropped,
        "shown": ans.shown(parsed, dropped) if valid else None,
    }
    out = bundle_dir / "answers"
    out.mkdir(mode=0o700, exist_ok=True)
    path = out / f"{record['asked_at'].replace(':', '').replace('-', '')}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(record, f, indent=1, ensure_ascii=False)
        f.write("\n")
    return path

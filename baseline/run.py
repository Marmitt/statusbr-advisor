"""Run the rules on one saved bundle and save the checked answer next to it."""

import hashlib
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

from advisor import answer as ans
from baseline import rules


class Refused(Exception):
    pass


def code_sha256() -> str:
    """One hash of the baseline's own source, stamped in every answer: the
    evaluation's baseline answers must all say the same one."""
    h = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        h.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return h.hexdigest()


def run(bundle_dir: Path) -> Path:
    bundle = json.loads((bundle_dir / "bundle.json").read_text())
    if not bundle.get("valid", False):
        raise Refused("this bundle is marked invalid (the Mac slept): collect again")
    started = time.monotonic()
    rule, answer = rules.decide(bundle)
    problems, dropped = ans.check(answer, bundle)
    seconds = round(time.monotonic() - started, 4)
    valid = not problems
    record = {
        "format": 1,
        "kind": "baseline",
        "bundle": bundle_dir.name,
        "baseline_sha256": code_sha256(),
        "made_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rule": rule,
        "seconds": seconds,
        "answer": answer,
        "valid": valid,
        "problems": problems,
        "dropped": dropped,
        "shown": ans.shown(answer, dropped) if valid else None,
    }
    out = bundle_dir / "baseline"
    out.mkdir(mode=0o700, exist_ok=True)
    path = out / f"{record['made_at'].replace(':', '').replace('-', '')}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(record, f, indent=1, ensure_ascii=False)
        f.write("\n")
    return path

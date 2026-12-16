"""python3 -m oncall collect <alert> --kubeconfig <reader file> --repo <clone>

Normally started by `python3 -m harness collect <alert>`, which mints the
10-minute reader kubeconfig and opens the Prometheus port-forward first.
Prints what was collected (titles, sizes, what is missing), never the content.
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from common.clean import visible
from oncall.collect import ALERTS, collect
from oncall.gitread import Git
from oncall.kube import Kube, Refused
from oncall.web import Web

ROOT = Path(__file__).resolve().parent.parent


def provenance(root: Path = ROOT) -> dict:
    """Which version of the collector made this bundle: bundles made by
    different versions must not be compared as if they were the same."""

    def git(*args: str) -> str:
        # Fixed arguments, on the collector's own repository.
        argv = ["git", "-C", str(root), *args]  # noqa: S607
        done = subprocess.run(argv, capture_output=True, text=True)  # noqa: S603
        return done.stdout.strip() if done.returncode == 0 else ""

    return {
        "commit": git("rev-parse", "HEAD") or "unknown",
        "changed_since_commit": bool(git("status", "--porcelain", "--", "oncall")),
    }


def write_bundle(bundle: dict, out: Path) -> Path:
    """runs/<UTC time>-<alert>/bundle.json, readable by you only."""
    out.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    folder = out / f"{stamp}-{bundle['alert']}"
    folder.mkdir(mode=0o700)
    path = folder / "bundle.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(bundle, f, indent=1, ensure_ascii=False)
        f.write("\n")
    return path


def summary(bundle: dict, path: Path) -> str:
    lines = [
        f"Bundle: {path}",
        f"  {bundle['section_bytes']:,} bytes of evidence "
        f"in {len(bundle['sections'])} sections, {bundle['took_seconds']} s",
    ]
    for s in bundle["sections"]:
        mark = " (cut)" if s["cut"] else ""
        lines.append(f"  {len(s['text'].encode()):>6,}  {s['title']}{mark}")
    for m in bundle["missing"]:
        lines.append(f"  missing: {m['what']}: {m['why']}")
    lines.append(f"  redacted: {bundle['redactions'] or 'nothing'}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m oncall")
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect", help="save an evidence bundle for one alert")
    c.add_argument("alert", choices=ALERTS)
    c.add_argument("--kubeconfig", type=Path, required=True)
    c.add_argument("--repo", type=Path, required=True, help="clone of statusbr-k8s")
    c.add_argument("--out", type=Path, default=ROOT / "runs")
    args = parser.parse_args(argv)
    try:
        bundle = collect(args.alert, Kube(args.kubeconfig), Web(), Git(args.repo))
    except Refused as e:
        print(f"REFUSED: {visible(e)}", file=sys.stderr)
        return 2
    bundle["collector"] = provenance()
    path = write_bundle(bundle, args.out)
    print(summary(bundle, path))
    if not bundle["valid"]:
        print(f"INVALID: {bundle['invalid_because']}. Collect again.", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())

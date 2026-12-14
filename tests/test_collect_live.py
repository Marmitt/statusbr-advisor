"""One real collection on the playground, and the cleanup after it.

Run with: ONCALL_LIVE=1 .venv/bin/pytest tests/test_collect_live.py
"""

import json
import os
import stat
import subprocess
import tempfile
from pathlib import Path

import pytest

from harness import collect as hc

pytestmark = pytest.mark.skipif(
    os.environ.get("ONCALL_LIVE") != "1", reason="needs the playground: ONCALL_LIVE=1"
)
ROOT = Path(__file__).resolve().parent.parent


def test_a_real_collection_saves_a_private_bundle_and_cleans_up():
    before = set((ROOT / "runs").glob("*/bundle.json"))
    assert hc.collect("StatusPageDown", ROOT) == 0
    new = set((ROOT / "runs").glob("*/bundle.json")) - before
    assert len(new) == 1
    path = new.pop()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    bundle = json.loads(path.read_text())
    assert bundle["section_bytes"] <= 32_000
    assert not [m for m in bundle["missing"] if m["why"].startswith("refused")]
    # Nothing left behind: no port-forward, no reader kubeconfig.
    assert not any(hc.listening(p) for p in hc.PORTS)
    assert not list(Path(tempfile.gettempdir()).glob("oncall-reader-*"))


@pytest.mark.parametrize("path", ["runs/x/bundle.json", "work/statusbr-k8s/x"])
def test_bundles_and_the_clone_are_ignored_by_git(path):
    # A fixed argument list; check-ignore exits 0 when the path is ignored.
    argv = ["git", "-C", str(ROOT), "check-ignore", "-q", path]
    assert subprocess.run(argv, check=False).returncode == 0  # noqa: S603, S607

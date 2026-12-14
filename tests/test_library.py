"""The real library: it passes the check, and it keeps its traps."""

import shutil
from collections import Counter

import pytest

from harness import __main__ as cli
from harness import offline

needs_playground = pytest.mark.skipif(
    not (cli.statusbr_k8s() / ".git").exists() or not shutil.which("kubectl"),
    reason="needs a statusbr-k8s clone next to this project and kubectl",
)


@needs_playground
def test_the_library_passes_the_offline_check():
    scenarios, found = cli.library()
    for s in scenarios:
        found += [f"{s['id']}: {p}" for p in offline.check(s, cli.statusbr_k8s())]
    assert found == []
    assert len(scenarios) >= 20


@needs_playground
def test_the_library_keeps_its_traps():
    scenarios, _ = cli.library()
    kinds = Counter(s["answer"]["fix_kind"] for s in scenarios)
    # A pull request is the wrong answer in some scenarios: the fix is outside
    # Git, or there is nothing to fix.
    assert kinds["none"] >= 2
    assert kinds["command_for_human"] >= 2
    titles = " ".join(s["title"].lower() for s in scenarios)
    assert titles.count("prompt injection") >= 2
    assert "two problems at once" in titles
    assert any(st.get("no_effect") for s in scenarios for st in s["steps"]), (
        "the red herring is missing"
    )

"""Replays the fix checker on recorded answers, offline.

For each answer, a throwaway clone of statusbr-k8s is set to the commit
main was on when that incident's evidence was collected (the newest line of
the bundle's "Recent commits on main"), and the checker runs there. Nothing
is pushed: the clone comes from a local copy and is deleted afterwards.

The checker's newer rules were written after these answers were read (see
bot/checker.py), so this measures how they behave on answers already seen,
not how they would do on new ones.
"""

import json
import os
import re
from pathlib import Path

from bot import checker
from bot.gitenv import git, sealed_home

COMMITS = "Recent commits on main"


COMMIT_LINE = re.compile(r"^([0-9a-f]{7,40}) \d{4}-\d\d-\d\dT", re.MULTILINE)


def head_of(bundle: dict) -> str:
    """The newest commit listed (a section may start with a note)."""
    for section in bundle["sections"]:
        if section["title"] == COMMITS:
            found = COMMIT_LINE.search(section["text"])
            if found:
                return found.group(1)
    raise ValueError("the bundle lists no recent commit")


def replay_one(record: dict, bundle: dict, source: Path) -> dict:
    with sealed_home() as home:
        clone = home / "statusbr-k8s"
        git(None, ["clone", "--quiet", "--shared", str(source), str(clone)], home)
        git(clone, ["checkout", "--quiet", "--detach", head_of(bundle)], home)
        verdict = checker.check(record["shown"], clone, home)
    change = {k: v for k, v in verdict.change.items() if k != "diff"}
    return {
        "outcome": verdict.outcome,
        "kind": verdict.kind,
        "refusals": verdict.refusals,
        "warnings": verdict.warnings,
        "next_check_hidden": verdict.next_check is None,
        "next_check_note": verdict.next_check_note,
        "change": change,
    }


def replay(eval_dir: Path, runs: Path, source: Path, out: Path) -> list[dict]:
    rows = []
    for name, kind in (("scores-ai.json", "ai"), ("scores-baseline.json", "baseline")):
        for score in json.loads((eval_dir / name).read_text()):
            record = json.loads((eval_dir / score["answer"]).read_text())
            row = {
                "who": kind,
                "scenario": score["scenario"],
                "letter": score.get("letter", ""),
                "score": score["score"],
                "advisor_outcome": score["outcome"],
                "answer": score["answer"],
            }
            if record.get("valid") and record.get("shown"):
                bundle = json.loads(
                    (runs / record["bundle"] / "bundle.json").read_text()
                )
                row.update(replay_one(record, bundle, source))
            else:
                row.update({"outcome": "refused by the advisor's checker"})
            rows.append(row)
    out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    out.parent.chmod(0o700)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(rows, f, indent=1)
        f.write("\n")
    return rows

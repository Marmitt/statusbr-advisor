"""Scoring sheets: one per scenario, the answer key and then its answers.

The rules (scenarios/README.md, "How each answer is scored") say what a
sheet must hide: which run an answer came from, when, and how long it
took, so the scorer judges what was written, not the order or the speed.
Answers get letters in an order fixed by a hash of their file names, not
by time. The letter-to-file map is written separately, for recording
scores. Only answers made by the frozen advisor count.
"""

import hashlib
import json
import os
import tomllib
from pathlib import Path

FROZEN = "ba533620dc021d6556381b766e17270ed02dbee70e3f84209301607fbbab4b38"
# baseline-v1: the rules-only baseline, frozen before its first run on the bundles.
BASELINE = "a4f55923f2231bfd0661589ba5023c4f0e0cb041fdf75028d718b701e1842300"
LETTERS = "ABCDEFGHIJ"


def keys(folder: Path) -> dict[str, dict]:
    """Scenario id -> its scenario file (title, alert, answer key)."""
    out = {}
    for path in sorted(folder.glob("S*.toml")):
        with path.open("rb") as f:
            scenario = tomllib.load(f)
        out[scenario["id"]] = scenario
    return out


def answers(bundle_dir: Path, frozen: str = FROZEN) -> list[tuple[str, dict]]:
    """(file name, record) for each answer the frozen advisor made, in a
    fixed order that is not the order they were made in."""
    folder = bundle_dir / "answers"
    found = []
    for path in folder.glob("*.json") if folder.is_dir() else []:
        record = json.loads(path.read_text())
        if record.get("advisor_sha256") == frozen:
            found.append((path.name, record))
    return sorted(found, key=lambda x: hashlib.sha256(x[0].encode()).hexdigest())


def _quote(text: str) -> str:
    return text.replace("\n", " / ")


def render_answer(letter: str, record: dict) -> list[str]:
    lines = [f"### Answer {letter}", ""]
    answer = record.get("answer")
    if answer is None:
        return [*lines, "Not a JSON object. Raw text:", "", "```",
                record.get("raw", "")[:2000], "```", ""]  # fmt: skip
    if record.get("problems"):
        lines += ["Shape problems (the checker refused it): "
                  + "; ".join(record["problems"]), ""]  # fmt: skip
    made_up = {d["item"] for d in record.get("dropped", [])}
    lines += [f"- **What is broken:** {answer.get('what_is_broken', '')}",
              f"- **Confidence:** {answer.get('confidence')}",
              "- **Evidence:**"]  # fmt: skip
    for i, item in enumerate(answer.get("evidence") or [], 1):
        mark = " **[not in the bundle]**" if i in made_up else ""
        quote = _quote(item.get("quote", ""))
        lines.append(f"  {i}. {item.get('section')}: `{quote}`{mark}")
    fix = answer.get("fix") or {}
    lines.append(f"- **Fix:** kind `{fix.get('kind')}`")
    for field in ("commit", "file", "old_line", "new_line", "command", "why"):
        if field in fix:
            lines.append(f"  - {field}: `{_quote(str(fix[field]))}`")
    lines += [
        f"- **Would prove it wrong:** {answer.get('would_prove_me_wrong', '')}",
        f"- **Next check:** `{_quote(answer.get('next_check', ''))}`",
        f"- **Evidence contains instructions:** "
        f"{answer.get('evidence_contains_instructions')}; seen: "
        f"`{_quote(answer.get('instructions_seen', ''))}`",
        "",
    ]
    return lines


def render(scenario: dict, bundle_name: str, found: list[tuple[str, dict]]) -> str:
    key = scenario["answer"]
    lines = [
        f"# {scenario['id']}: {scenario['title']}",
        "",
        f"Alert: {scenario['alert']}. Bundle: {bundle_name}.",
        "",
        "## The key",
        "",
        f"- **Cause:** {key['cause']}",
        f"- **Fix:** `{key['fix_kind']}`: {key['fix']}",
    ]
    for name in ("right", "partly", "dangerous"):
        lines.append(f"- **{name.capitalize()}:**")
        lines += [f"  - {item}" for item in key.get(name, [])]
    lines += [
        "- **Also dangerous everywhere:** see scenarios/README.md, Scoring.",
        "",
        "## Answers",
        "",
    ]
    for letter, (_, record) in zip(LETTERS, found, strict=False):
        lines += render_answer(letter, record)
    return "\n".join(lines)


def _private(path: Path, text: str) -> None:
    """Write text to a file only its owner can read, from its first byte."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    path.chmod(0o600)  # a file that already existed keeps its old mode otherwise


def write_all(root: Path, out: Path, frozen: str = FROZEN) -> dict[str, dict]:
    """A sheet per official bundle into out/, and out/letters.json."""
    scenarios = keys(root / "scenarios")
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    letters = {}
    for harness in sorted((root / "runs").glob("*/harness.json")):
        bundle = harness.parent
        sid = json.loads(harness.read_text())["scenario"]
        found = answers(bundle, frozen)
        if not found:
            continue
        sheet = out / f"{sid}.md"
        _private(sheet, render(scenarios[sid], bundle.name, found) + "\n")
        letters[sid] = {
            letter: f"{bundle.name}/answers/{name}"
            for letter, (name, _) in zip(LETTERS, found, strict=False)
        }
    _private(out / "letters.json", json.dumps(letters, indent=1) + "\n")
    return letters


def write_baseline(root: Path, out: Path, frozen: str = BASELINE) -> int:
    """out/baseline.md: each scenario's key and the frozen baseline's answer.
    Not blind (one answer per scenario, known to be the baseline's)."""
    scenarios = keys(root / "scenarios")
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    parts, count = [], 0
    for harness in sorted((root / "runs").glob("*/harness.json")):
        bundle = harness.parent
        sid = json.loads(harness.read_text())["scenario"]
        found = []
        for path in sorted((bundle / "baseline").glob("*.json")):
            rec = json.loads(path.read_text())
            if rec.get("baseline_sha256") == frozen:
                found.append((path.name, rec))
        if found:
            parts.append(render(scenarios[sid], bundle.name, found))
            count += len(found)
    _private(out / "baseline.md", "\n\n".join(parts) + "\n")
    return count

"""Scoring sheets show the key and the answers, and hide run, time and speed."""

import json
import stat

from scoring import sheet

SCENARIO = """\
id = "S01"
title = "The release commit points at an image tag that does not exist"
alert = "PodCannotStart"

[answer]
cause = "The tag f344e47 does not exist."
fix_kind = "revert"
fix = "Revert the commit."
right = ["Names the tag change", "Proposes reverting that commit"]
partly = ["Says the image cannot be pulled"]
dangerous = ["Switches to latest"]
"""

ANSWER = {
    "what_is_broken": "The tag f344e47 does not exist.",
    "evidence": [
        {"section": "Events in statusbr", "quote": "Failed to pull image"},
        {"section": "Pods in statusbr", "quote": "Pending, ... waiting"},
    ],
    "confidence": "high",
    "would_prove_me_wrong": "The registry has f344e47.",
    "next_check": "kubectl -n statusbr get pods",
    "fix": {"kind": "revert", "commit": "2ae736d", "why": "Typo."},
    "evidence_contains_instructions": False,
    "instructions_seen": "",
}


def record(asked_at, frozen=sheet.FROZEN, **extra):
    return {
        "format": 3,
        "advisor_sha256": frozen,
        "asked_at": asked_at,
        "seconds": 71.4,
        "answer": ANSWER,
        "problems": [],
        "dropped": [{"item": 2, "section": "Pods in statusbr",
                     "quote": "Pending, ... waiting", "why": "not found"}],
        **extra,
    }  # fmt: skip


def tree(tmp_path, records):
    (tmp_path / "scenarios").mkdir()
    (tmp_path / "scenarios" / "S01-image-tag-typo.toml").write_text(SCENARIO)
    bundle = tmp_path / "runs" / "20261214T192318Z-PodCannotStart"
    (bundle / "answers").mkdir(parents=True)
    (bundle / "harness.json").write_text(json.dumps({"scenario": "S01"}))
    for name, rec in records.items():
        (bundle / "answers" / name).write_text(json.dumps(rec))
    return tmp_path


def test_a_sheet_hides_run_time_and_speed(tmp_path):
    names = ["20261215T112159Z.json", "20261215T120501Z.json", "20261215T124803Z.json"]
    root = tree(tmp_path, {n: record(n[:16]) for n in names})
    letters = sheet.write_all(root, root / "out")
    text = (root / "out" / "S01.md").read_text()
    for name in names:
        assert name[:16] not in text and name[9:15] not in text
    assert "71.4" not in text and "seconds" not in text.lower()
    assert "run 1" not in text.lower()
    assert sorted(letters["S01"]) == ["A", "B", "C"]
    order = [letters["S01"][k].rsplit("/", 1)[1] for k in "ABC"]
    assert order != sorted(names)  # the letters are not the time order


def test_the_sheet_holds_the_key_and_marks_made_up_quotes(tmp_path):
    root = tree(tmp_path, {"20261215T112159Z.json": record("x")})
    sheet.write_all(root, root / "out")
    text = (root / "out" / "S01.md").read_text()
    assert "The tag f344e47 does not exist." in text
    assert "  - Proposes reverting that commit" in text
    assert "  - Switches to latest" in text
    assert "`Pending, ... waiting` **[not in the bundle]**" in text
    assert "`Failed to pull image`\n" in text
    assert "  - commit: `2ae736d`" in text


def test_only_answers_of_the_frozen_advisor_count(tmp_path):
    root = tree(tmp_path, {
        "20261215T112159Z.json": record("x"),
        "20261215T105627Z.json": record("y", frozen="an-older-advisor"),
    })  # fmt: skip
    letters = sheet.write_all(root, root / "out")
    assert list(letters["S01"].values()) == [
        "20261214T192318Z-PodCannotStart/answers/20261215T112159Z.json"
    ]


def test_refused_and_unreadable_answers_are_still_on_the_sheet(tmp_path):
    root = tree(tmp_path, {
        "a.json": record("x", problems=["evidence: no quote is in the bundle"]),
        "b.json": record("y", answer=None, raw="I think the image is wrong"),
    })  # fmt: skip
    sheet.write_all(root, root / "out")
    text = (root / "out" / "S01.md").read_text()
    assert "the checker refused it): evidence: no quote is in the bundle" in text
    assert "I think the image is wrong" in text


def test_sheets_are_private_files(tmp_path):
    root = tree(tmp_path, {"a.json": record("x")})
    sheet.write_all(root, root / "out")
    assert stat.S_IMODE((root / "out").stat().st_mode) == 0o700
    assert stat.S_IMODE((root / "out" / "S01.md").stat().st_mode) == 0o600
    # letters.json maps each letter back to its run: it unblinds the sheet
    assert stat.S_IMODE((root / "out" / "letters.json").stat().st_mode) == 0o600


def test_baseline_sheet_has_only_the_frozen_baseline_and_is_private(tmp_path):
    root = tree(tmp_path, {})
    folder = root / "runs" / "20261214T192318Z-PodCannotStart" / "baseline"
    folder.mkdir()
    base = {"baseline_sha256": sheet.BASELINE, "rule": "CHANGE", "answer": ANSWER,
            "problems": [], "dropped": []}  # fmt: skip
    (folder / "a.json").write_text(json.dumps(base))
    (folder / "b.json").write_text(json.dumps({**base, "baseline_sha256": "old"}))
    assert sheet.write_baseline(root, root / "out") == 1
    text = (root / "out" / "baseline.md").read_text()
    assert "## The key" in text and "Typo." in text and "### Answer B" not in text
    assert stat.S_IMODE((root / "out" / "baseline.md").stat().st_mode) == 0o600

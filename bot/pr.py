"""The pull request's title and text, built from a checked answer.

Everything the assistant wrote, every quote and every git subject goes
inside a code block. There GitHub renders nothing: no @mention (which would
notify a stranger), no link, no image, no HTML, no "fixes #1" closing an
issue. Each block's fence is longer than any run of backticks inside it, so
quoted text cannot close its block and escape. The only Markdown outside
the blocks is this module's own template, plus values checked against a
fixed shape (an alert name, a hash, a date, a file path).

Control and direction characters are made visible (common/clean.py), so
GitHub shows a reviewer that they were there. The finished text is run
through the collector's redactor once more and cut to a fixed size: it is
the one thing that leaves the laptop (decision 8).
"""

import re

from bot.checker import Verdict
from common.clean import visible
from oncall.redact import redact

ALERT = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,62}$")
MAX_BODY = 60_000  # GitHub refuses over 65,536 characters
MAX_FIELD = 1_000


def fence(text: str, lang: str = "text") -> str:
    """A code block no backtick run inside it can close."""
    text = visible(text)[: MAX_FIELD * 20]
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{lang}\n{text}\n{ticks}"


def title(alert: str, verdict: Verdict) -> str:
    change = verdict.change
    if verdict.kind == "revert":
        return f"oncall: {alert}: revert {change['commit'][:7]} (draft, needs a person)"
    return (f"oncall: {alert}: put back one line in {change['file']} "
            "(draft, needs a person)")  # fmt: skip


def body(record: dict, bundle: dict, verdict: Verdict) -> tuple[str, int]:
    """(the text, how many redactions it needed). Template plus code blocks."""
    shown = record["shown"]
    change = verdict.change
    out = [
        "**Proposed by statusbr-advisor-bot, from an AI diagnosis. It may be "
        "wrong.** The bot cannot merge (only the repository admin can update "
        "main). A person reads the evidence and the change below, then decides.",
        "",
    ]
    if verdict.warnings:
        out += ["### Read first", ""]
        out += [fence(w) for w in verdict.warnings]
        out.append("")

    out += ["### What the assistant thinks is broken", "",
            fence(shown["what_is_broken"]), "",
            f"Confidence: **{shown['confidence']}**", "",
            "### Evidence", "",
            "Quoted from the evidence bundle; each quote was checked to be "
            "really there (quotes that were not are removed).", ""]  # fmt: skip
    for item in shown["evidence"]:
        out += [fence(f"[{item['section']}]\n{item['quote']}"), ""]
    out += ["### What would prove it wrong", "",
            fence(shown["would_prove_me_wrong"]), "",
            "### Next check (read-only)", ""]  # fmt: skip
    if verdict.next_check is None:
        out += [f"Not shown: {verdict.next_check_note.removeprefix('hidden: ')}.", ""]
    else:
        out += [fence(verdict.next_check), ""]

    if verdict.kind == "revert":
        out += [f"### The change: revert {change['commit'][:7]}", "",
                f"Committed {change['date']}. What reverting it undoes "
                "(the original commit, shown as it was made):", "",
                fence(change["subject"]), "",
                fence(change["diff"], "diff")]  # fmt: skip
        if change.get("diff_cut"):
            out.append(f"({change['diff_cut']} more lines not shown here.)")
    else:
        out += [f"### The change: line {change['line_number']} of "
                f"`{change['file']}`", "",
                fence(f"-{change['old']}\n+{change['new']}", "diff"), "",
                "It puts back the line taken out by:", "",
                fence(change["restores"])]  # fmt: skip
    out += ["", "Why, in the assistant's words:", "", fence(shown["fix"]["why"]), ""]

    built = ", ".join(f"`{root}`" for root in change.get("built", [])) or "nothing"
    out += [
        "---",
        f"Alert **{bundle['alert']}**; evidence collected "
        f"{bundle['collected_at']} (UTC). Answer by `{record['model']}` "
        f"(sha256 {record['model_sha256'][:12]}), advisor "
        f"{record['advisor_sha256'][:12]}. Checked by the bot's fix checker; "
        f"builds checked offline: {built}.",
    ]
    text, counts = redact(visible("\n".join(out)))
    if len(text) > MAX_BODY:
        text = text[:MAX_BODY] + "\n\n(cut: too long)"
    return text, sum(counts.values())

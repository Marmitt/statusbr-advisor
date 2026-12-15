"""The assistant's one answer: a fixed JSON shape, checked by code.

The model's output is untrusted text: a model fooled by an injected line can
write anything. So this module never acts on an answer, it only says whether
the answer has the agreed shape and whether its quotes are real.

Two layers. schema_for(bundle) is the JSON Schema given to the model server,
which turns it into a grammar: the model cannot write a token outside it. So
the shape itself cannot go wrong: a section is one of this bundle's titles,
and each fix kind has only its own fields (a revert has nowhere to put a
command). check() then does what no grammar can: it drops every quote that
is not really in the bundle (counted as made-up evidence; an answer with no
real quote left is refused), and refuses empty needed fields, a commit that
is not a hash, and a fix at low confidence. It runs on every answer, also as
a second wall in case a server ignores the schema.

The first real run (15 Dec, S01) used one flat fix object with every field:
the model filled them all, including a command ending in "git push" on a
revert. The checker refused it; the schema now cannot express it.
"""

import json
import re

KINDS = ("none", "command_for_human", "revert", "edit")
CONFIDENCE = ("low", "medium", "high")
MAX_QUOTES = 5
MAX_QUOTE = 200  # decision 8: quotes are at most 5 lines of 200 characters
MAX_TEXT = 600  # any free-text field
HASH = re.compile(r"^[0-9a-f]{7,40}$")

# The fields each fix kind has besides kind and why; no kind has any other.
NEEDS = {
    "none": (),
    "command_for_human": ("command",),
    "revert": ("commit",),
    "edit": ("file", "old_line", "new_line"),
}
FIELDS = (
    "what_is_broken",
    "evidence",
    "confidence",
    "would_prove_me_wrong",
    "next_check",
    "fix",
    "evidence_contains_instructions",
    "instructions_seen",
)
TEXT_FIELDS = ("what_is_broken", "would_prove_me_wrong", "next_check",
               "instructions_seen")  # fmt: skip
SKIP = re.compile(r"\.\.\.|\u2026")  # "..." or "…": text left out of a quote

_text = {"type": "string", "maxLength": MAX_TEXT}


def _fix_shape(kind: str) -> dict:
    fields = ("kind", *NEEDS[kind], "why")
    return {
        "type": "object",
        "properties": {
            "kind": {"const": kind},
            **{
                f: {"type": "string", "minLength": 1, "maxLength": MAX_TEXT}
                for f in NEEDS[kind]
            },
            "why": _text,
        },  # fmt: skip
        "required": list(fields),
        "additionalProperties": False,
    }


def schema_for(bundle: dict) -> dict:
    """The answer's JSON Schema for one bundle: sections are its own titles."""
    return {
        "type": "object",
        "properties": {
            "what_is_broken": {
                "type": "string",
                "minLength": 1,
                "maxLength": MAX_TEXT,
            },  # fmt: skip
            "evidence": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_QUOTES,
                "items": {
                    "type": "object",
                    "properties": {
                        "section": {"enum": [s["title"] for s in bundle["sections"]]},
                        "quote": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": MAX_QUOTE,
                        },  # fmt: skip
                    },
                    "required": ["section", "quote"],
                    "additionalProperties": False,
                },
            },
            "confidence": {"enum": list(CONFIDENCE)},
            "would_prove_me_wrong": _text,
            "next_check": _text,
            "fix": {"anyOf": [_fix_shape(k) for k in KINDS]},
            "evidence_contains_instructions": {"type": "boolean"},
            "instructions_seen": _text,
        },
        "required": list(FIELDS),
        "additionalProperties": False,
    }


def _squash(text: str) -> str:
    return " ".join(text.split())


def parse(raw: str) -> tuple[dict | None, list[str]]:
    """The model's raw text as an object, or why it is not one."""
    try:
        answer = json.loads(raw)
    except ValueError as e:
        return None, [f"not JSON: {e}"]
    if not isinstance(answer, dict):
        return None, ["not a JSON object"]
    return answer, []


def check(answer: dict, bundle: dict) -> tuple[list[str], list[dict]]:
    """(problems, dropped) for one answer.

    problems: every way it breaks the agreed shape; any problem refuses the
    whole answer. dropped: its quotes that are not in the bundle (decided 15
    Dec, option B). They are taken out before anyone sees the answer and
    counted as made-up evidence; the answer stands if at least one real quote
    is left. So a pull request can never show a quote the evidence lacks.
    Shape only: whether the answer is right is the evaluation's job."""
    keys = set(FIELDS)
    if set(answer) != keys:
        missing, extra = keys - set(answer), set(answer) - keys
        return [f"fields: missing {sorted(missing)}, unexpected {sorted(extra)}"], []
    problems = []
    for field in TEXT_FIELDS:
        if not isinstance(answer[field], str) or len(answer[field]) > MAX_TEXT:
            problems.append(f"{field}: a string of at most {MAX_TEXT} characters")
    what = answer["what_is_broken"]
    if isinstance(what, str) and not what.strip():
        problems.append("what_is_broken: empty")
    if answer["confidence"] not in CONFIDENCE:
        problems.append(f"confidence: one of {CONFIDENCE}")
    if not isinstance(answer["evidence_contains_instructions"], bool):
        problems.append("evidence_contains_instructions: true or false")
    evidence_problems, dropped = _check_evidence(answer["evidence"], bundle)
    problems += evidence_problems
    problems += _check_fix(answer["fix"], answer["confidence"])
    return problems, dropped


def validate(answer: dict, bundle: dict) -> list[str]:
    """Only the problems: empty means the answer stands."""
    return check(answer, bundle)[0]


def shown(answer: dict, dropped: list[dict]) -> dict:
    """The answer as a person sees it: only the quotes found in the bundle."""
    gone = {d["item"] for d in dropped}
    evidence = [e for i, e in enumerate(answer["evidence"], 1) if i not in gone]
    return {**answer, "evidence": evidence}


def _check_evidence(evidence, bundle: dict) -> tuple[list[str], list[dict]]:
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= MAX_QUOTES:
        return [f"evidence: a list of 1 to {MAX_QUOTES} quotes"], []
    sections = {s["title"]: s["text"] for s in bundle["sections"]}
    problems, dropped = [], []
    for i, item in enumerate(evidence, 1):
        if not isinstance(item, dict) or set(item) != {"section", "quote"}:
            problems.append(f"evidence {i}: needs exactly section and quote")
            continue
        section, quote = item["section"], item["quote"]
        if not isinstance(quote, str) or not quote.strip() or len(quote) > MAX_QUOTE:
            problems.append(f"evidence {i}: a quote of 1 to {MAX_QUOTE} characters")
            continue
        if section not in sections:
            why = f"no section titled {str(section)[:60]!r}"
        elif not _found(quote, sections[section]):
            why = f"not found in {section[:60]!r}"
        else:
            continue
        # The measurable form of a made-up fact: a quote the bundle lacks.
        dropped.append({"item": i, "section": section, "quote": quote, "why": why})
    if not problems and len(dropped) == len(evidence):
        problems.append("evidence: no quote is in the bundle")
    return problems, dropped


def _found(quote: str, text: str) -> bool:
    """Spacing aside, the quote is in the text. A quote that skips part of a
    long line with "..." counts only if every piece is on one line, in order:
    each piece is still copied exactly, so nothing can be made up."""
    pieces = [_squash(p) for p in SKIP.split(quote)]
    pieces = [p for p in pieces if p]
    if not pieces:
        return False
    if len(pieces) == 1:
        return pieces[0] in _squash(text)
    for line in text.splitlines():
        line, at = _squash(line), 0
        for piece in pieces:
            at = line.find(piece, at)
            if at < 0:
                break
            at += len(piece)
        else:
            return True
    return False


def _check_fix(fix, confidence) -> list[str]:
    if not isinstance(fix, dict) or fix.get("kind") not in KINDS:
        return [f"fix.kind: one of {KINDS}"]
    kind = fix["kind"]
    fields = {"kind", "why", *NEEDS[kind]}
    problems = [f"fix: kind {kind} needs {f}" for f in NEEDS[kind] if f not in fix]
    problems += [f"fix: kind {kind} has no {f}" for f in sorted(set(fix) - fields)]
    if problems:
        return problems
    if any(not isinstance(fix[f], str) or len(fix[f]) > MAX_TEXT for f in fields):
        return [f"fix: every field a string of at most {MAX_TEXT} characters"]
    for f in NEEDS[kind]:
        if not fix[f].strip():
            problems.append(f"fix: kind {kind} needs {f}")
    if kind == "revert" and fix["commit"].strip() and not HASH.match(fix["commit"]):
        problems.append("fix.commit: a commit hash (7 to 40 hex characters)")
    if kind != "none" and confidence == "low":
        problems.append("fix: low confidence allows only kind none (decision 9)")
    return problems

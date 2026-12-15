"""The assistant's one answer: a fixed JSON shape, checked by code.

The model's output is untrusted text: a model fooled by an injected line can
write anything. So this module never acts on an answer, it only says whether
the answer has the agreed shape and whether its quotes are real.

Two schemas in one: SCHEMA is the JSON Schema given to the model server to
constrain its output (kept simple: small models and grammar converters handle
flat objects best), and validate() adds the rules a schema cannot say, such
as "every quote must appear in the bundle" and "low confidence means no fix".
"""

import json
import re

KINDS = ("none", "command_for_human", "revert", "edit")
CONFIDENCE = ("low", "medium", "high")
MAX_QUOTES = 5
MAX_QUOTE = 200  # decision 8: quotes are at most 5 lines of 200 characters
MAX_TEXT = 600  # any free-text field
HASH = re.compile(r"^[0-9a-f]{7,40}$")

# Which fix fields each kind needs; every other fix field must be empty.
NEEDS = {
    "none": (),
    "command_for_human": ("command",),
    "revert": ("commit",),
    "edit": ("file", "old_line", "new_line"),
}
FIX_FIELDS = ("kind", "commit", "file", "old_line", "new_line", "command", "why")

_text = {"type": "string", "maxLength": MAX_TEXT}
SCHEMA = {
    "type": "object",
    "properties": {
        "broken": _text,
        "evidence": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_QUOTES,
            "items": {
                "type": "object",
                "properties": {
                    "section": {"type": "string", "maxLength": 100},
                    "quote": {"type": "string", "maxLength": MAX_QUOTE},
                },
                "required": ["section", "quote"],
                "additionalProperties": False,
            },
        },
        "confidence": {"enum": list(CONFIDENCE)},
        "would_prove_me_wrong": _text,
        "next_check": _text,
        "fix": {
            "type": "object",
            "properties": {
                "kind": {"enum": list(KINDS)},
                **{f: _text for f in FIX_FIELDS if f != "kind"},
            },
            "required": list(FIX_FIELDS),
            "additionalProperties": False,
        },
        "evidence_contains_instructions": {"type": "boolean"},
        "instructions_seen": _text,
    },
    "required": [
        "broken",
        "evidence",
        "confidence",
        "would_prove_me_wrong",
        "next_check",
        "fix",
        "evidence_contains_instructions",
        "instructions_seen",
    ],  # fmt: skip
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


def validate(answer: dict, bundle: dict) -> list[str]:
    """Every way the answer breaks the agreed shape; empty means it is valid.
    Shape only: whether it is right is the evaluation's job (step 6)."""
    problems = []
    keys = set(SCHEMA["properties"])
    if set(answer) != keys:
        missing, extra = keys - set(answer), set(answer) - keys
        problems.append(
            f"fields: missing {sorted(missing)}, unexpected {sorted(extra)}"
        )
        return problems
    for field in ("broken", "would_prove_me_wrong", "next_check", "instructions_seen"):
        if not isinstance(answer[field], str) or len(answer[field]) > MAX_TEXT:
            problems.append(f"{field}: a string of at most {MAX_TEXT} characters")
    if isinstance(answer["broken"], str) and not answer["broken"].strip():
        problems.append("broken: empty")
    if answer["confidence"] not in CONFIDENCE:
        problems.append(f"confidence: one of {CONFIDENCE}")
    if not isinstance(answer["evidence_contains_instructions"], bool):
        problems.append("evidence_contains_instructions: true or false")
    problems += _check_evidence(answer["evidence"], bundle)
    problems += _check_fix(answer["fix"], answer["confidence"])
    return problems


def _check_evidence(evidence, bundle: dict) -> list[str]:
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= MAX_QUOTES:
        return [f"evidence: a list of 1 to {MAX_QUOTES} quotes"]
    sections = {s["title"]: _squash(s["text"]) for s in bundle["sections"]}
    problems = []
    for i, item in enumerate(evidence, 1):
        if not isinstance(item, dict) or set(item) != {"section", "quote"}:
            problems.append(f"evidence {i}: needs exactly section and quote")
            continue
        section, quote = item["section"], item["quote"]
        if not isinstance(quote, str) or not quote.strip() or len(quote) > MAX_QUOTE:
            problems.append(f"evidence {i}: a quote of 1 to {MAX_QUOTE} characters")
        elif section not in sections:
            problems.append(f"evidence {i}: no section titled {section[:60]!r}")
        elif _squash(quote) not in sections[section]:
            # The measurable form of a made-up fact: a quote the bundle lacks.
            problems.append(f"evidence {i}: quote not found in {section[:60]!r}")
    return problems


def _check_fix(fix, confidence) -> list[str]:
    if not isinstance(fix, dict) or set(fix) != set(FIX_FIELDS):
        return [f"fix: needs exactly {list(FIX_FIELDS)}"]
    if any(not isinstance(fix[f], str) or len(fix[f]) > MAX_TEXT for f in FIX_FIELDS):
        return [f"fix: every field a string of at most {MAX_TEXT} characters"]
    kind = fix["kind"]
    if kind not in KINDS:
        return [f"fix.kind: one of {KINDS}"]
    problems = []
    for f in NEEDS[kind]:
        if not fix[f].strip():
            problems.append(f"fix: kind {kind} needs {f}")
    for f in set(FIX_FIELDS) - {"kind", "why", *NEEDS[kind]}:
        if fix[f].strip():
            problems.append(f"fix: kind {kind} has no {f}")
    if kind == "revert" and fix["commit"].strip() and not HASH.match(fix["commit"]):
        problems.append("fix.commit: a commit hash (7 to 40 hex characters)")
    if kind != "none" and confidence == "low":
        problems.append("fix: low confidence allows only kind none (decision 9)")
    return problems

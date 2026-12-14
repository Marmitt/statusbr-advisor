"""Replace anything that looks secret with [REDACTED:kind], before it is saved.

This is the second line of defence. The first is that the reader identity
cannot open Secrets at all (deploy/rbac.yaml). Patterns miss formats they do
not know, so this only catches the usual ways a secret slips into a log, an
event, a diff or a URL.

Deliberately missing: a rule for "long random-looking strings". It would
erase git SHAs, image tags and digests, which are often the evidence itself
(a wrong image tag is a whole scenario).
"""

import re
from collections import Counter

_KEY = (
    r"[\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key"
    r"|private[_-]?key|credentials?)[\w.-]*|[\w.-]*_pass|pass"
)
# A value on the same line: quoted, or up to the next space or separator.
# Not starting with { or [, so `secretKeyRef: {name: ...}` and our own
# [REDACTED:...] marks are left alone.
_VALUE = r"\"[^\"\n]*\"|'[^'\n]*'|[^\s\"',;&{}\[\]]+"
_HARMLESS = {"", "true", "false", "null", "none", "<none>", "''", '""'}

# (kind, pattern). Order matters: whole blocks and known formats first, then
# the generic `key=value` rule, which must not swallow a mark already made.
_RULES = [
    (
        "private_key",
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
        r"(?:.*?-----END [A-Z0-9 ]*PRIVATE KEY-----|.*\Z)",
    ),
    ("jwt", r"\beyJ[\w-]{5,}\.eyJ[\w-]{5,}\.[\w-]{10,}"),
    ("github_token", r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{22,})"),
    ("anthropic_key", r"\bsk-ant-[\w-]{20,}"),
    ("aws_access_key", r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    ("slack_token", r"\bxox[abposr]-[\w-]{10,}"),
]
_COMPILED = [(kind, re.compile(rx, re.DOTALL)) for kind, rx in _RULES]

# scheme://user:password@host -> scheme://user:[REDACTED:url_password]@host
_URL = re.compile(r"\b([a-z][a-z0-9+.-]*://[^/\s:@]+):([^@\s/]+)@", re.IGNORECASE)
# The credential needs a digit or a capital after its first letter, so the
# words "Basic Authentication" are left alone (base64 of "user:pass123" has
# no digit, so a digit alone was not enough).
_BEARER = re.compile(
    r"\b((?i:Bearer|Basic))(\s+)((?=[\w.~+/-]+[0-9A-Z])[\w.~+/-]{8,}=*)"
)
# key=value, key: value, "key": "value", --key=value, on one line.
_PAIR = re.compile(
    rf"(?P<key>\b(?:{_KEY}))(?P<quote>[\"']?)(?P<sep>[ \t]*[:=][ \t]*)"
    rf"(?P<value>{_VALUE})",
    re.IGNORECASE,
)
# An environment variable split over two fields, in YAML or JSON:
#   - name: DB_PASSWORD          {"name": "DB_PASSWORD", "value": "hunter2"}
#     value: hunter2
# (the line break may be followed by a diff's "+", "-" or " ")
_ENV = re.compile(
    rf"(?P<head>\bname[\"']?[ \t]*:[ \t]*[\"']?(?:{_KEY})[\"']?[ \t]*"
    rf"(?:,[ \t]*|\n[+ -]?[ \t]*)"
    rf"[\"']?value[\"']?[ \t]*:[ \t]*)(?P<value>{_VALUE})",
    re.IGNORECASE,
)


def _mark(kind: str) -> str:
    return f"[REDACTED:{kind}]"


def redact(text: str) -> tuple[str, Counter]:
    """Return the text with secrets replaced, and how many of each kind."""
    found: Counter = Counter()

    def counted(kind, template):
        def replace(match):
            found[kind] += 1
            return match.expand(template)

        return replace

    for kind, pattern in _COMPILED:
        text = pattern.sub(counted(kind, _mark(kind)), text)

    def url(match):
        if match.group(2).startswith("[REDACTED:"):
            return match.group(0)
        found["url_password"] += 1
        return f"{match.group(1)}:{_mark('url_password')}@"

    text = _URL.sub(url, text)
    text = _BEARER.sub(counted("auth_header", rf"\1\2{_mark('auth_header')}"), text)

    def value(kind, prefix_groups):
        def replace(match):
            raw = match.group("value")
            if raw.strip("\"'").lower() in _HARMLESS or "[REDACTED:" in raw:
                return match.group(0)
            found[kind] += 1
            return "".join(match.group(g) for g in prefix_groups) + _mark(kind)

        return replace

    text = _ENV.sub(value("env_value", ["head"]), text)
    text = _PAIR.sub(value("secret_value", ["key", "quote", "sep"]), text)
    return text, found

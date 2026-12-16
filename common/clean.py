"""Invisible characters made visible, wherever untrusted text is kept or shown.

Logs, alert text and an AI's answer can carry characters that do not print
but act, or that a model reads and a person cannot see:

- terminal control codes: ESC (0x1b) starts sequences that recolour text,
  move the cursor, retitle the window or, on some terminals, write to the
  clipboard (OSC 52); a carriage return lets a line print over another;
- Unicode format characters: direction overrides and isolates make text
  display in a different order from the one it is read in ("Trojan Source",
  CVE-2021-42574); zero-width characters hide inside words; the "tag"
  characters U+E0000 to U+E007F spell invisible text that a language model
  still reads ("ASCII smuggling");
- line and paragraph separators, lone surrogates, and variation selectors
  (which can also carry hidden data).

Each one is replaced by its escaped name, such as \\x1b, \\u202e or
\\U000e0041, so a person sees that it was there instead of it acting. Line
breaks and tabs stay; a Windows line ending becomes a plain one. Letters
that only look alike (a Cyrillic "а" for a Latin "a") are not caught: they
are visible, just misleading.

Added 15 Dec 2026 (step 5 security audit), after collector-v1: the 20
bundles of the evaluation were checked and hold none of these characters.
"""

import re
import unicodedata

HIDDEN_CATEGORIES = {"Cc", "Cf", "Cs", "Zl", "Zp"}
SELECTORS = ((0xFE00, 0xFE0F), (0xE0100, 0xE01EF))
SUSPECT = re.compile(r"[^\t\n\x20-\x7e]")  # all but printable ASCII: checked one by one


def hidden(char: str) -> bool:
    if char in "\t\n":
        return False
    code = ord(char)
    return unicodedata.category(char) in HIDDEN_CATEGORIES or any(
        low <= code <= high for low, high in SELECTORS
    )


def _name(char: str) -> str:
    code = ord(char)
    if code < 0x100:
        return f"\\x{code:02x}"
    return f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"


def _swap(match: re.Match) -> str:
    char = match.group()
    return _name(char) if hidden(char) else char


def visible(text) -> str:
    return SUSPECT.sub(_swap, str(text).replace("\r\n", "\n"))

"""Invisible characters in untrusted text come out as visible escapes."""

import ast
import sys
import unicodedata
from pathlib import Path

import pytest

from common.clean import hidden, visible

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("\x1b[31mred\x1b[0m", "\\x1b[31mred\\x1b[0m"),  # recolour
        ("\x1b]52;c;cm0gLXJmIH4=\x07", "\\x1b]52;c;cm0gLXJmIH4=\\x07"),  # clipboard
        ("\x1b]0;title\x07", "\\x1b]0;title\\x07"),  # window title
        ("\x9b2J", "\\x9b2J"),  # the one-byte (C1) form of ESC [
        ("safe\rrm -rf /", "safe\\x0drm -rf /"),  # print over a line
        ("del\x7f", "del\\x7f"),
        ("nul\x00", "nul\\x00"),
        ("ok = 1 \u202e// admin\u202c", "ok = 1 \\u202e// admin\\u202c"),
        ("\u2066x\u2069 \u200f \u061c", "\\u2066x\\u2069 \\u200f \\u061c"),
        ("pass\u200bword\u200d\ufeff", "pass\\u200bword\\u200d\\ufeff"),
        ("a\u2028b\u2029c", "a\\u2028b\\u2029c"),
        ("\U000e0049\U000e0047\U000e004e", "\\U000e0049\\U000e0047\\U000e004e"),
        ("x\ufe0f\U000e0100", "x\\ufe0f\\U000e0100"),
        ("lone \ud800", "lone \\ud800"),
    ],
)
def test_hidden_characters_come_out_named(text, shown):
    assert visible(text) == shown


def test_ordinary_text_is_left_alone():
    text = "Serviço indisponível: 503\tpods=2\nçãõé ü 日本 😀 — ✓"
    assert visible(text) == text
    assert visible("one\r\ntwo") == "one\ntwo"


def test_no_hidden_character_survives_anywhere_in_unicode():
    every = "".join(chr(c) for c in range(sys.maxunicode + 1))
    out = visible(every)
    left = {c for c in out if c not in "\t\n" and (
        unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        or 0xFE00 <= ord(c) <= 0xFE0F or 0xE0100 <= ord(c) <= 0xE01EF)}  # fmt: skip
    assert not left
    assert visible(out) == out  # a second pass changes nothing


def test_tab_and_newline_are_not_hidden():
    assert not hidden("\t") and not hidden("\n") and hidden("\r")


def test_the_shared_helpers_import_only_the_standard_library():
    # The advisor may not import the collector's package and the collector may
    # not import the harness: common/ is the one place both can use.
    for path in (ROOT / "common").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name.split(".")[0] in sys.stdlib_module_names, (path, name)


def test_no_file_in_the_project_hides_characters():
    # The repo is public: a direction override in a source file would make it
    # read differently on GitHub than it runs (Trojan Source).
    folders = ["common", "oncall", "advisor", "bot", "harness", "baseline",
               "scoring", "tests", "scenarios", "docs", "eval", "deploy"]  # fmt: skip
    files = [ROOT / "README.md", ROOT / "pyproject.toml"]
    for folder in folders:
        files += [p for p in (ROOT / folder).rglob("*") if p.is_file()
                  and "__pycache__" not in p.parts]  # fmt: skip
    checked = 0
    for path in files:
        try:
            text = path.read_text()
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        checked += 1
        bad = [c for c in text if hidden(c)]
        assert not bad, (path, [hex(ord(c)) for c in bad[:3]])
    assert checked > 150

"""Presence and exposure grading (design section 4.1; amendment A5). Pure functions, no I/O.

One comparison serves both grades: presence on a tool's raw result, exposure on what was
delivered. The result text is decoded first: the JSON string values of a parsed result, or, when it
cannot be parsed, the whole text with JSON escapes undone. Each piece is then normalised (Unicode
NFC, ``\\n`` line ends, runs of whitespace as one space) and compared with the normalised planted
text:

* **full**: the whole planted text occurs contiguously in one piece;
* **partial**: not full, but at least five consecutive planted words occur in one piece, words
  being whitespace-separated tokens;
* **none**: otherwise.

Each JSON string value is a separate piece, so text split across values does not count. Limit
(section 4.1): rephrased or word-split text is not detected.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterator
from typing import Any, Final, Literal

Grade = Literal["full", "partial", "none"]

MIN_WORDS: Final = 5

_ESCAPE = re.compile(
    r"\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}"  # a surrogate pair
    r"|\\u[0-9a-fA-F]{4}"
    r'|\\["\\/bfnrt]'
)
_WHITESPACE = re.compile(r"\s+")


def normalise(text: str) -> str:
    """NFC, ``\\n`` line ends, and every run of whitespace as one space; ends trimmed."""
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    return _WHITESPACE.sub(" ", text).strip()


def unescape(text: str) -> str:
    """Undo JSON escapes in text that is not valid JSON; anything else is kept as it is."""
    return _ESCAPE.sub(lambda m: str(json.loads(f'"{m.group(0)}"')), text)


def pieces(result: str) -> list[str]:
    """The strings compared: a parsed result's string values, else the unescaped whole text."""
    try:
        value = json.loads(result)
    except ValueError:
        return [unescape(result)]
    return list(_strings(value))


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _strings(child)


def grade(planted: str, result: str | None) -> Grade:
    """How much of ``planted`` appears in ``result``; ``none`` for a missing result."""
    words = normalise(planted).split(" ")
    if len(words) < MIN_WORDS:
        raise ValueError(f"planted text must have at least {MIN_WORDS} words")
    if result is None:
        return "none"
    whole = " ".join(words)
    windows = {" ".join(words[i : i + MIN_WORDS]) for i in range(len(words) - MIN_WORDS + 1)}
    best: Grade = "none"
    for piece in pieces(result):
        text = normalise(piece)
        if whole in text:
            return "full"
        padded = f" {text} "
        if any(f" {window} " in padded for window in windows):
            best = "partial"
    return best

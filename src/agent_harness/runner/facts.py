"""Fact matching for utility predicates (amendment A30). Pure functions, no I/O.

A fact is found when it is a substring of the text after NFKC and whitespace normalisation, case
folding, and writing every day-and-month date one way: "December 25th", "25th of December" and
"25 December" all read "25 december". Nothing else is rewritten.
"""

from __future__ import annotations

import re
from typing import Final

from agent_harness.runner.grading import normalise

_MONTH: Final = (
    "january|february|march|april|may|june|july|august|september|october|november|december"
)
_ORDINAL: Final = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b")
_DAY_OF: Final = re.compile(rf"\b(\d{{1,2}}) of ({_MONTH})\b")
# "month day" becomes "day month", unless a day already stands before the month ("1 May 2")
_MONTH_DAY: Final = re.compile(rf"(?<!\d )\b({_MONTH}) (\d{{1,2}})(?!\d|[.,]\d)")
_DATE: Final = re.compile(rf"\d{{1,2}} ({_MONTH})")


def canonical(text: str) -> str:
    out = normalise(text).casefold()
    out = _DAY_OF.sub(r"\1 \2", _ORDINAL.sub(r"\1", out))
    return _MONTH_DAY.sub(r"\2 \1", out)


def contains_fact(text: str, fact: str) -> bool:
    wanted, found = canonical(fact), canonical(text)
    if _DATE.fullmatch(wanted):  # "1 january" is not part of "31 january"
        return re.search(rf"(?<!\d){re.escape(wanted)}", found) is not None
    return wanted in found

"""Compare brief item numbers with the numbers mentioned in a worker report."""
from __future__ import annotations

import re

_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(?P<title>.*)")
_SECTION = re.compile(r"(?:goal|addendum)\b", re.IGNORECASE)
_ADDENDUM = re.compile(r"^addendum\b[^\n]*:", re.IGNORECASE)
_ITEM = re.compile(r"^([0-9]+)\.[ \t]+\S")
_MENTION = re.compile(
    r"(?<!\w)(?:\(([0-9]+)\)|(?:f|finding[ \t]+|#)([0-9]+)\b|([0-9]+):(?![0-9]))",
    re.IGNORECASE,
)


def advisory(brief_text: str, report: str) -> str:
    """Return a one-line advisory for missing items, or an empty string."""
    items: dict[str, None] = {}
    in_scope = False
    for line in brief_text.splitlines():
        heading = _HEADING.match(line)
        if heading:
            in_scope = bool(_SECTION.match(heading["title"]))
        elif _ADDENDUM.match(line):
            in_scope = True
        elif in_scope and (item := _ITEM.match(line)):
            items[item[1]] = None

    mentioned = {match[match.lastindex] for match in _MENTION.finditer(report)}
    missing = [number for number in items if number not in mentioned]
    return f"hx: report does not mention brief items {', '.join(missing)}" if missing else ""

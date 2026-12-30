"""Classify workbook cell requirements without inferring authority to read a file.

A formula mention normally requires the live-capable workflow. The exception
is a complete, unconditional instruction to deliver literal cells. Never drop
the rest of a sentence after a ban, e.g. "no formulas except in totals".
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

MENTION = re.compile(r"\b(?:formula(?:s|e)?|recalculat\w*|linked\s+cells?|dynamic\s+cells?)\b", re.I)
BOUNDARY = re.compile(r"(?<=[.!?;])(?=\s|$)|\n")
FORMULAS = r"(?:(?:live|excel|spreadsheet|cell|worksheet)\s+){0,2}formula(?:s|e)?"
OBJECT = rf"(?:any\s+)?{FORMULAS}(?:\s+or\s+(?:linked\s+cells|macros))?"
SCOPE = r"(?:\s+in\s+(?:the\s+|this\s+)?(?:output\s+)?(?:workbook|spreadsheet))?"
VALUES = (
    r"(?:(?:literal|numeric|constant|hard[- ]?coded|final)\s+){0,3}"
    r"(?:values|cells|numbers|constants|literals)"
)
# No arbitrary phrase, path, file name, conjunction or user data can be
# swallowed by the rule for a standalone instruction.
DIRECT = re.compile(
    rf"(?:please\s+)?(?:"
    rf"no\s+{OBJECT}{SCOPE}"
    rf"|(?:please\s+)?(?:do\s+not|don't|never)\s+(?:put|enter|use|write|include|insert|add)\s+{OBJECT}{SCOPE}"
    rf"|avoid\s+(?:using\s+)?{OBJECT}"
    rf"|{FORMULAS}\s+(?:are|is)\s+(?:not\s+(?:allowed|permitted)|forbidden|prohibited)"
    rf"|(?:the\s+)?(?:workbook|spreadsheet)\s+(?:must|should)\s+(?:contain|have)\s+no\s+{OBJECT}"
    rf"|formula[- ]free\s+(?:workbook|spreadsheet)\s+(?:is\s+)?required"
    rf"|(?:use|store|enter|write|provide|save|output)\s+{VALUES}(?:\s+only)?(?:,\s*|\s+)"
    rf"(?:not|without|instead\s+of|rather\s+than)\s+{OBJECT}"
    rf"|(?:all\s+)?cells\s+must\s+be\s+{VALUES}\s+without\s+{OBJECT}"
    rf")(?:,?\s+please)?",
    re.I,
)
PARENTHETICAL = re.compile(
    rf"(?:use|store|enter|write|provide|save|output)\s+"
    rf"(?:the\s+same\s+(?:two|2)\s+rows,\s+including\s+(?:the\s+)?headers?,\s+and\s+)?"
    rf"{VALUES}(?:\s+only)?\s*\(\s*no\s+{FORMULAS}(?:,\s*no\s+(?:links|macros))?\s*\)",
    re.I,
)


def directions(text: str):
    """Yield statements and whether the entire statement is a cell-only ban."""
    previous = ""
    for statement in BOUNDARY.split(text):
        raw = statement.strip()
        if not raw:
            continue
        body = raw.removesuffix(".").removesuffix("!").removesuffix(";").strip()
        governed = previous.endswith((":", ";", ",", "-")) or bool(
            re.search(
                r"\b(?:if|unless|example|template|when|provided\s+that)\b[^.!?]*$", previous, re.I
            )
        )
        literal = not governed and bool(DIRECT.fullmatch(body) or PARENTHETICAL.fullmatch(body))
        yield raw, literal
        previous = raw


def literal_only(text: str) -> bool:
    """Require every reference to formulas or live cells to be fully negated."""
    if not MENTION.search(text):
        return False
    confirmed = False
    for statement, ban in directions(text):
        if MENTION.search(statement):
            if not ban:
                return False
            confirmed = True
    return confirmed


def needs_live_review(text: str) -> bool:
    return bool(MENTION.search(text)) and not literal_only(text)


def requires_literals(contracts, path: str) -> bool:
    """Enforce a whole-book restriction only on the sole named XLSX output."""
    return (
        path in contracts.outputs
        and PurePosixPath(path).suffix.lower() == ".xlsx"
        and sum(PurePosixPath(p).suffix.lower() == ".xlsx" for p in contracts.outputs) == 1
        and literal_only(contracts.instruction)
    )

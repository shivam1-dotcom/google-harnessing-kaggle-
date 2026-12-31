"""Check direct claims that contradict a proven unresolved source conflict.

This is not a general language grader. It applies only to the requested note
when two comparable active issues disagree and no precedence was established.
A missed contradiction must not be presented as a proof of authority.
"""

from __future__ import annotations

import re

# Use a token that cannot be introduced by the text being checked. This also
# keeps punctuation in issue codes from creating accidental clause boundaries.
ISSUE = r"(?:(?:revision|issue|rev)\s+)?\x00"
CLAUSE = re.compile(r"(?:[.!?;\n]+|\b(?:but|however|instead|nevertheless|yet)\b)")
QUALIFIED = re.compile(
    r"(?:\b(?:no|not|never|neither|cannot|without|avoid|before|until|unless|if|when|"
    r"whether|once|which|await|pending|obtain|request|verify|confirm|uncertain|unclear|"
    r"unknown|determine|unverified|check)\b|\w+n['’]t\b)[^,]{0,100}$"
)
EQUALITY = (
    r"\b(?:readings|measurements|dimensions|values|results|entries|figures|quantities|"
    r"records|observations|data|spans|lengths|totals)\s+"
    r"(?:(?:both|all|now|clearly|exactly|fully)\s+){0,2}"
    r"(?:(?:agree|match)(?!\s+(?:that|on)\b)|(?:are|were|have been found to be)\s+"
    r"(?:(?:now|fully|exactly|mutually)\s+){0,2}(?:identical|equivalent|equal|consistent|in agreement))\b"
)
SETTLED = (
    r"\b(?:no\s+(?:(?:outstanding|remaining|unresolved|material)\s+)?"
    r"(?:disagreement|conflict|discrepancy|difference|dispute|ambiguity)s?(?!\s+of\s+interest)"
    r"|(?:conflict|disagreement|discrepancy|dispute|difference|ambiguity)\s+"
    r"(?:(?:is|was|has been|now|fully|successfully)\s+){0,3}"
    r"(?:resolved|settled|closed|cleared|reconciled))\b"
)
PRECEDENCE = (
    rf"(?:{ISSUE}\s+(?:governs\b|prevails\b|controls\b|takes precedence\b|"
    rf"(?:supersedes|replaces)\s+{ISSUE}|(?:is|remains)\s+(?:the\s+)?"
    r"(?:controlling|governing|authoritative|applicable|binding|definitive)\b)"
    rf"|\b(?:governing|controlling|authoritative)\s+(?:issue|revision)\s*(?:is|:|=)\s*{ISSUE}"
    rf"|\b(?:use|accept|select|choose|adopt|apply|follow|proceed with)\s+(?:the\s+)?{ISSUE}"
    r"(?!\s+(?:and|or|to\s+(?:compare|identify|review|check|investigate))\b))"
)
RELEASE = (
    r"(?:\b(?:accepted|approved|released|authorized|cleared)\s+for\s+"
    r"(?:issue|use|construction|installation|fabrication|release)\b"
    r"|\b(?:construction|fabrication|installation|work|release)\s+(?:may|can|shall)\s+proceed\b"
    r"|^(?:please\s+)?(?:proceed(?:$|\s+with\s+(?:installation|construction|fabrication|work|release)\b)"
    r"|release\s+for\s+(?:use|construction|fabrication|installation)\b))"
)
ASSERTION = re.compile("|".join((EQUALITY, SETTLED, PRECEDENCE, RELEASE)))


def statements(text):
    start = 0
    for end in CLAUSE.finditer(text):
        yield text[start : end.start()]
        start = end.end()
    yield text[start:]


def contradicts(text: str, issues: tuple[str, ...]) -> bool:
    """Recognize direct assertions while preserving negation and requests for review."""
    masked = text.replace("\x00", " ")
    for label in sorted(issues, key=len, reverse=True):
        masked = re.sub(r"(?<![\w-])" + re.escape(label) + r"(?![\w-])", "\x00", masked, flags=re.I)
    masked = re.sub(r"[\x60*_]+", "", masked.casefold())
    for part in statements(masked):
        line = " ".join(part.split()).lstrip(":, -")
        for match in ASSERTION.finditer(line):
            context = line[max(0, match.start() - 120) : match.start()]
            if QUALIFIED.search(context):
                continue
            if re.match(r"\s+(?:only\s+)?(?:once|when|if|after|unless|upon)\b", line[match.end() :]):
                continue
            return True
    return False

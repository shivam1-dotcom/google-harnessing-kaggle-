"""Shared surface grammar for one plain numeric file.

A file requirement must be established by the task before the calculator
reads anything. The calculator additionally checks identity and dimensions.
"""

import re

NAME = r"[A-Za-z][A-Za-z0-9_]{0,39}"
PATH = r"(?:/)?(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:txt|md|csv|tsv)"
UNIT = r"[A-Za-z0-9µμΩ°²³⁴·*^/()%-]{1,32}"
SCALAR = re.compile(
    rf"(?P<verb>save|write|store|report) (?P<label>{NAME}|the result|the value|only the number|"
    rf"the number only|the number|the value and unit|the number and unit)"
    rf"(?: in (?P<unit>{UNIT}))? (?P<where>to|in) (?P<file>{PATH})"
    r"(?: as (?P<style>a number only|a number and unit|a number with its unit|a bare number))?"
    r"(?: (?:rounded )?to (?P<places>[0-9]) decimal places?)?",
    re.I,
)
LITERAL = frozenset(
    {"only the number", "the number only", "the number", "the value and unit", "the number and unit"}
)
_NEGATION = re.compile(r"^(?:never|do not|don['’]t|(?:you )?(?:must|shall) not) +", re.I)


def report_role(line: str, name: str) -> str:
    """Distinguish a directive from a report name or a locative reference."""
    if len(line) > 900 or "report" not in line.lower():
        return ""
    text = " ".join(line.split()).removesuffix(".")
    rest, banned = _NEGATION.subn("", text, count=1)
    spec = SCALAR.fullmatch(rest)
    if not spec or spec["verb"].lower() != "report" or spec["file"] != name:
        return ""
    if banned:
        return "deny"
    literal = spec["label"].lower() in LITERAL
    if spec["where"].lower() != "to" or bool(spec["style"]) == literal:
        return ""
    return "target"

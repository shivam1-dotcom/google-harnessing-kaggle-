"""Shared surface grammar for one plain numeric file.

A file requirement must be established by the task before the calculator
reads anything. The calculator additionally checks identity and dimensions.
"""

import re
from decimal import Decimal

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


# An imperative expresses the operation only. A named quantity must use
# "by ...ing", which rules out using the target itself as a third operand.
_PAIR = re.compile(
    rf"(?P<verb>add|subtract|multiply|divide|adding|subtracting|multiplying|dividing) "
    rf"(?P<a>{NAME}) (?P<link>from|and|by|to) (?P<b>{NAME})"
    r"(?:(?: and(?: then)? |, then )"
    r"(?P<scale>multiply|divide|multiplying|dividing) (?:the result )?by "
    rf"(?P<factor>{NAME}|(?:0|[1-9][0-9]{{0,7}})(?:\.[0-9]{{1,8}})?))?",
    re.I,
)
_SPOKEN = {
    ("add", "to"): "+",
    ("add", "and"): "+",
    ("subtract", "from"): "-",
    ("multiply", "by"): "*",
    ("divide", "by"): "/",
}
_BASE = {"adding": "add", "subtracting": "subtract", "multiplying": "multiply", "dividing": "divide"}
_RESERVED = frozenset(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy "
    "eighty ninety hundred thousand million half twice "
    "if unless before after otherwise without then not never or and from by to it them".split()
)


def verbal_formula(text: str, *, named: bool) -> str | None:
    """Translate only a complete arithmetic instruction on verbatim field names."""
    match = _PAIR.fullmatch(text)
    if not match:
        return None
    verb = match["verb"].lower()
    if (verb in _BASE) != named:
        return None
    op = _SPOKEN.get((_BASE.get(verb, verb), match["link"].lower()))
    a, b, factor = match["a"], match["b"], match["factor"]
    if not op or any(w and w.lower() in _RESERVED for w in (a, b, factor)):
        return None
    if op == "-":
        a, b = b, a
    formula = a + " " + op + " " + b
    if not factor:
        return formula
    scale = match["scale"].lower()
    if (scale in _BASE) != named or (factor[0].isdigit() and not Decimal(factor)):
        return None
    suffix = "*" if _BASE.get(scale, scale) == "multiply" else "/"
    return f"({formula}) {suffix} {factor}"

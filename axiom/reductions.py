"""Recognize explicit arithmetic in a single instruction with named measurements.

No operation follows from units alone. The balance checks below use the
roles from the text, independently of how the graph expression was built.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from .evidence import ZERO, exact_convert, exact_unit
from .relative import relative
from .scalar_syntax import _NEGATION, _RESERVED, NAME, PATH, SCALAR, UNIT

_LABELS = r"arithmetic mean|average|sum|product"
_LIST = re.compile(rf"(?P<op>{_LABELS}) of (?P<items>{NAME}(?:, {NAME}){{0,6}},? and {NAME})", re.I)
_CHANGE = re.compile(
    rf"(?P<op>percentage change|signed change|change) from (?P<a>{NAME}) to (?P<b>{NAME})", re.I
)
_RATIO = re.compile(rf"ratio of (?P<a>{NAME}) to (?P<b>{NAME})", re.I)
_PLAIN = re.compile(r"^(?:find|calculate|compute|determine|evaluate) the (.+)$", re.I)
_INLINE = re.compile(r"^(write|save|store) the (.{1,240}?) (in .{1,300})$", re.I)

# Long names are accepted for a numeric file only. If a unit must be
# printed, the instruction has to supply the exact symbol to use.
_WORDS = {
    "millimetre": "mm",
    "millimeter": "mm",
    "centimetre": "cm",
    "centimeter": "cm",
    "metre": "m",
    "meter": "m",
    "kilometre": "km",
    "kilometer": "km",
    "litre": "L",
    "liter": "L",
    "millilitre": "mL",
    "milliliter": "mL",
    "gram": "g",
    "kilogram": "kg",
    "newton": "N",
    "kilonewton": "kN",
    "joule": "J",
    "kilojoule": "kJ",
    "watt": "W",
    "kilowatt": "kW",
    "volt": "V",
    "ampere": "A",
    "milliampere": "mA",
    "pascal": "Pa",
    "kilopascal": "kPa",
    "megapascal": "MPa",
    "hour": "h",
    "minute": "min",
    "second": "s",
    "watt-hour": "Wh",
    "kilowatt-hour": "kWh",
    "ampere-hour": "Ah",
    "milliampere-hour": "mAh",
    "kiloampere-hour": "kAh",
    "megawatt-hour": "MWh",
    "hectare": "ha",
    "tonne": "t",
}
_NAMES = {label + ending: unit for label, unit in _WORDS.items() for ending in ("", "s")}
_NAMES.update(
    {
        "foot": "ft",
        "feet": "ft",
        "inch": "in",
        "inches": "in",
        "hertz": "Hz",
        "kilohertz": "kHz",
        "kips": "kip",
    }
)
_NAMES.update(
    {
        prefix + " " + label: unit + power
        for label, unit in _NAMES.copy().items()
        if unit in {"mm", "cm", "m", "km", "ft", "in"}
        for prefix, power in (("square", "2"), ("cubic", "3"))
    }
)
_NAMES.update({"percent": "%"})
_SPELLED = re.compile(
    rf"(.{{1,140}}) in ([A-Za-z-]+(?: [A-Za-z-]+)?) ((?:to|in) {PATH}.{{0,115}})", re.I
)


def spelled_unit(label: str) -> bool:
    """A unit name in prose does not prescribe an abbreviation to print."""
    return label.casefold() in _NAMES


_BEFORE_PATH = re.compile(
    r"(?:please )?(?P<verb>report|enter|put|record|store|save|write) "
    r"(?:the|its) (?P<subject>[a-z][a-z0-9_-]{0,34}(?: [a-z][a-z0-9_-]{0,34}){0,4}) "
    rf"in (?P<unit>{UNIT}(?: [a-z-]{{1,24}})?) as a "
    r"(?:bare number|number (?:only|alone|without (?:a )?units?)) "
    rf"(?:in|to|into) (?P<path>{PATH})"
    r"(?: (?:rounded )?to (?P<places>[0-9]) decimal places?)?",
    re.ASCII | re.I,
)
_NON_SUBJECT = re.compile(
    r"\b(?:or|and|if|not|never|no|only|unless|when|except|then|either|may|instead|"
    r"optional|example|from|in|by|into|at|for|to|using|use|read|given|shown|found|"
    r"provided|stored|written|is|has|was|are|were|as|file|report|write|enter|save|"
    r"without|avoid|each|per|every|all|numbers|lines|results|units|rows|columns|values)\b",
    re.ASCII | re.I,
)


def bare_output(line):
    """Bind an explicit numerical format that precedes the path.

    The written unit describes the requested quantity. It is not part
    of the file. Do not supply an equation or infer any input authority.
    """
    if len(line) > 450 or "number" not in line.lower():
        return None
    out = _BEFORE_PATH.fullmatch(line)
    if (
        not out
        or _NON_SUBJECT.search(out["subject"])
        or not out["path"].lower().endswith((".txt", ".md"))
    ):
        return None
    try:
        exact_unit(_NAMES.get(out["unit"].casefold(), out["unit"]))
    except (ValueError, ArithmeticError):
        return None
    return out


def bare_role(line: str, name: str) -> str:
    """Only the complete imperative distinguishes these verbs from nouns."""
    if len(line) > 900 or "number" not in line.lower():
        return ""
    text = " ".join(line.split()).removesuffix(".")
    body, denied = _NEGATION.subn("", text, count=1)
    cmd = bare_output(body)
    if not cmd or cmd["verb"].lower() not in {"report", "enter"} or cmd["path"] != name:
        return ""
    return "deny" if denied else "target"


def destination_line(line):
    out = SCALAR.fullmatch(line)
    if out and (not out["unit"] or not spelled_unit(out["unit"])):
        return out
    phrase = _SPELLED.fullmatch(line)
    if not phrase or not (unit := _NAMES.get(phrase[2].casefold())):
        return None
    out = SCALAR.fullmatch(f"{phrase[1]} in {unit} {phrase[3]}")
    if not out or "unit" in (out["style"] or out["label"]).lower():
        return None
    return out


def requested_unit(label, out):
    """Keep written symbols literal and map an unprinted unit name unambiguously."""
    named = _NAMES.get(label.casefold()) if label else None
    if named and "unit" in (out["style"] or out["label"]).lower():
        return None
    units = {u for u in (named or label, out["unit"]) if u}
    return units.pop() if len(units) == 1 else None


@dataclass(frozen=True)
class Reduction:
    kind: str
    names: tuple[str, ...]

    @classmethod
    def parse(cls, text):
        if not text or not (verb := _PLAIN.fullmatch(text)):
            return None
        phrase = verb[1]
        if m := _LIST.fullmatch(phrase):
            operation = m["op"].lower()
            items = tuple(re.split(r", and |, | and ", m["items"], flags=re.I))
            if len(items) == 2 and "," in m["items"]:
                return None
        elif m := _CHANGE.fullmatch(phrase):
            operation = m["op"].lower()
            items = (m["a"], m["b"])
        elif m := _RATIO.fullmatch(phrase):
            operation = "ratio"
            items = (m["a"], m["b"])
        else:
            return None
        words = {w.casefold() for w in items}
        if not all(re.fullmatch(NAME, item, re.ASCII) for item in items):
            return None
        if len(words) != len(items) or words & (
            _RESERVED | {"all", "none", "using", "each", "per", "in", "only", "except"}
        ):
            return None
        return cls(operation, items)

    @property
    def formula(self):
        if self.kind == "sum":
            return " + ".join(self.names)
        if self.kind in ("arithmetic mean", "average"):
            return "(" + " + ".join(self.names) + ") / " + str(len(self.names))
        if self.kind == "product":
            return " * ".join(self.names)
        a, b = self.names
        if self.kind == "ratio":
            return f"{a} / {b}"
        if self.kind == "percentage change":
            return f"({b} - {a}) / {a}"
        if self.kind in ("change", "signed change"):
            return f"{b} - {a}"
        raise ValueError("unknown reduction")

    def accepts(self, unit):
        if self.kind == "percentage change":
            return unit == "%"
        if self.kind == "ratio":
            return unit in ("1", "%")
        return True

    def confirms(self, fields, unit, answer):
        if fields.keys() != set(self.names) or not self.accepts(unit):
            return False
        pairs = [(fields[k]["value"], fields[k]["unit"]) for k in self.names]
        if self.kind == "product":
            scale, dimension, _ = exact_unit(unit)
            remaining = answer * scale
            axes = list(dimension)
            zero = False
            for raw, label in reversed(pairs):
                factor, source, _ = exact_unit(label)
                axes = [x - y for x, y in zip(axes, source, strict=True)]
                value = Fraction(raw) * factor
                if value:
                    remaining /= value
                else:
                    zero = True
            return tuple(axes) == ZERO and remaining == (0 if zero else 1)
        if self.kind in ("percentage change", "ratio"):
            (a, first), (b, second) = pairs
            start = Fraction(a)
            end = exact_convert(b, second, first)
            ratio = exact_convert(answer, unit, "1")
            if self.kind == "ratio":
                return bool(end) and end * ratio == start
            # Without a convention, a nonpositive baseline is ambiguous.
            return start > 0 and start * (1 + ratio) == end
        values = [exact_convert(v, u, unit) for v, u in pairs]
        if self.kind in ("change", "signed change"):
            return values[0] + answer == values[1]
        if self.kind == "sum":
            return answer - sum(values[1:]) == values[0]
        if self.kind in ("arithmetic mean", "average"):
            return sum(v - answer for v in values) == 0
        return False


def inline(line):
    m = _INLINE.fullmatch(line)
    if not m:
        return None
    method = "Find the " + m[2]
    reduction = Reduction.parse(method)
    output = m[1] + " the result " + m[3]
    if not reduction and (directed := relative(method, output)):
        reduction, output = directed
    target = destination_line(output)
    if (
        not reduction
        or not target
        or not target["style"]
        or not target["unit"]
        or not reduction.accepts(target["unit"])
    ):
        return None
    return method, output, target["file"]


def reduction_role(line: str, name: str) -> str:
    """Resolve 'from' as a measured operand only in a complete instruction."""
    if len(line) > 900 or not re.search(r"\b(?:change|from)\b", line, re.I):
        return ""
    directive, denied = _NEGATION.subn("", " ".join(line.split()).removesuffix("."), count=1)
    match = inline(directive)
    if not match or match[2] != name:
        return ""
    return "deny" if denied else "target"


def expand(parts):
    """Expand a complete two-sentence request into the usual three clauses."""
    if len(parts) == 2 and (match := inline(parts[1])):
        return [parts[0], match[0], match[1]]
    return parts

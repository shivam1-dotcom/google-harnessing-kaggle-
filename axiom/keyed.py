"""Interpret a complete request to convert one measurement in a named register."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .evidence import exact_unit
from .forms import extension, positive_inputs
from .locations import INSPECT, RISK, SHEET, lookup_scope
from .measurement import UNIT, Operation, parse
from .requirements import FILE, Contracts, destination

# Words are case-insensitive. SI symbols are not. Never pluralize by
# stripping a trailing "s" from a symbol (notably m/s).
_WORDS = {
    "metre": "m",
    "meter": "m",
    "millimetre": "mm",
    "millimeter": "mm",
    "centimetre": "cm",
    "centimeter": "cm",
    "kilometre": "km",
    "kilometer": "km",
    "second": "s",
    "minute": "min",
    "hour": "h",
    "gram": "g",
    "kilogram": "kg",
    "newton": "N",
    "kilonewton": "kN",
    "pascal": "Pa",
    "kilopascal": "kPa",
    "megapascal": "MPa",
    "watt": "W",
    "kilowatt": "kW",
    "milliwatt": "mW",
    "joule": "J",
    "kilojoule": "kJ",
    "volt": "V",
    "millivolt": "mV",
    "kilovolt": "kV",
    "ampere": "A",
    "milliampere": "mA",
    "amp": "A",
    "litre": "L",
    "liter": "L",
    "millilitre": "mL",
    "milliliter": "mL",
    "ohm": "ohm",
    "foot": "ft",
    "feet": "ft",
    "inch": "in",
    "inches": "in",
}
WORDS = {**_WORDS, **{k + "s": v for k, v in _WORDS.items() if v not in {"ft", "in"}}}
KINDS = {
    "voltage": "V",
    "current": "A",
    "power": "W",
    "energy": "J",
    "resistance": "ohm",
    "mass": "kg",
    "time": "s",
    "duration": "s",
    "volume": "m3",
    "area": "m2",
    "force": "N",
    "pressure": "Pa",
    "stress": "Pa",
    "speed": "m/s",
    "velocity": "m/s",
    "flow rate": "m3/s",
    "length": "m",
    "height": "m",
    "width": "m",
    "depth": "m",
    "diameter": "m",
    "distance": "m",
    "span": "m",
    "frequency": "Hz",
}
PLACES = dict(zip("zero one two three four five six seven eight nine".split(), range(10), strict=True))
SEPARATOR = r"(?:[.,;] | and |, then | then )"
KEY = r"""(?P<quote>["']?)([A-Za-z0-9][A-Za-z0-9_-]{0,62})(?P=quote)"""
LABEL = r"[A-Za-z][A-Za-z0-9_-]{0,36}(?: [A-Za-z][A-Za-z0-9_-]{0,36}){0,3}?"
REQUEST = re.compile(
    rf"(?:for|find|select|locate|look up) (?:the )?({LABEL})(?: | ?[:=#] ?){KEY}"
    rf"(?:{SEPARATOR}| )convert (?:the |its )?({LABEL}) from ({UNIT}) (?:to|into) ({UNIT})"
    rf"{SEPARATOR}(?:write|save|put|store|output) (.+)",
    re.I | re.ASCII,
)
OUTPUT = re.compile(
    rf"(?:(?:only|just) )?(?:the |an? )?(?:(integer|decimal) )?(?:({UNIT}) )?"
    rf"(?:value|number|result|integer)(?: in ({UNIT}))?(?: only)?"
    r"(?:,? (?:without (?:a |the )?units?(?: symbol)?|no units?))?"
    r"(?:,? to ([a-z]+|[0-9]) decimal places?)?",
    re.I | re.ASCII,
)


def symbol(label: str) -> str:
    return WORDS.get(label.casefold(), label).translate(str.maketrans("²³⁴", "234"))


@dataclass(frozen=True)
class Reading:
    selector: str
    subject: str
    field: str

    @property
    def selectors(self):
        name = self.selector.casefold()
        return {name, name.removesuffix(" id")}


@dataclass(frozen=True)
class Conversion(Reading):
    operation: Operation
    places: int | None


def _format(text: str, target: str) -> int | None:
    """Accept either placement of the path, without dropping a qualifier."""
    layout = re.fullmatch(r"(?:@ (?:containing|with) (.+)|(.+?) (?:to|into|in|as) @)", text, re.I)
    if not layout:
        raise ValueError("unrecognized destination")
    content = layout[1] or layout[2]
    match = OUTPUT.fullmatch(content)
    if not match:
        raise ValueError("unrecognized numeric format")
    kind, prefix, suffix, digits = match.groups()
    if sum(u is not None for u in (prefix, suffix)) > 1 or (
        (prefix or suffix) and symbol(prefix or suffix) != target
    ):
        raise ValueError("unconfirmed output unit")
    if re.search(r"\binteger\b", content, re.I):
        if digits or (kind and kind.lower() != "integer"):
            raise ValueError("conflicting precision")
        return 0
    if not digits:
        return None
    return int(digits) if digits.isdigit() else PLACES[digits.lower()]


def instruction(c: Contracts, extensions: set[str], *, allow_on_sheet=False) -> str | None:
    """Isolate the instruction between a positively requested input and one hard output."""
    c = lookup_scope(c)
    if (
        len(c.instruction) > 1800
        or len(c.sources) != 1
        or len(c.outputs) != 1
        or c.excluded
        or RISK.search(c.instruction)
        or not positive_inputs(c, extensions=extensions, direct=INSPECT)
    ):
        return None
    text = " ".join(c.instruction.split())
    try:
        src, out = FILE.finditer(text)
        origin, target = [destination(next(v for v in m.groups() if v), c.workdir) for m in (src, out)]
        if (
            origin not in c.sources
            or not INSPECT.fullmatch(text[: src.start()].strip())
            or extension(target) != ".txt"
            or c.permit(target) != target
            or c.outputs[target].strength != "hard"
        ):
            return None
        tail = text[src.end() : out.start()] + "@" + text[out.end() :]
        if extension(origin) == ".xlsx":
            (sheet,) = SHEET.finditer(text)
            if not src.end() <= sheet.start() < out.start():
                return None
            if allow_on_sheet and text[src.end() : sheet.start()].strip().casefold() == "on":
                tail = tail[sheet.end() - src.end() :]
            else:
                tail = SHEET.sub("", tail)
        return tail.strip(" ,.;")
    except (ArithmeticError, KeyError, ValueError):
        return None


def requested(c: Contracts) -> Conversion | None:
    text = instruction(c, {".csv", ".tsv", ".json", ".xlsx"})
    if not text:
        return None
    try:
        match = REQUEST.fullmatch(text)
        if not match:
            return None
        selector, _, key, field, original, final, layout = match.groups()
        a, b = symbol(original), symbol(final)
        op = parse(f"convert from {a} to {b}", None)
        if not op or a == b:
            return None
        kind = KINDS.get(field.casefold())
        if kind and exact_unit(kind)[1] != exact_unit(a)[1]:
            return None
        return Conversion(selector, key, field, op, _format(layout, b))
    except (ArithmeticError, KeyError, ValueError):
        return None

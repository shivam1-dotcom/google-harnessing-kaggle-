"""Directed percentage changes with a stated, strictly positive reference.

"Percentage change" follows the existing signed convention. A requested
drop or rise supplies an additional constraint on the direction of change.
Always verify the closing measurement in its own units before rounding.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from .evidence import exact_convert, exact_unit
from .scalar_syntax import _RESERVED, NAME, PATH

_UNITS = {
    "length": "m",
    "distance": "m",
    "width": "m",
    "height": "m",
    "area": "m2",
    "volume": "m3",
    "duration": "s",
    "mass": "kg",
    "speed": "m/s",
    "flow rate": "m3/s",
    "force": "N",
    "pressure": "Pa",
    "power": "W",
    "voltage": "V",
    "current": "A",
    "resistance": "ohm",
    "energy": "J",
    "frequency": "Hz",
}
_UP = {"rise", "increase", "gain"}
_DOWN = {"drop", "decrease", "loss", "reduction"}
_FLAGS = re.I | re.ASCII
_METHOD = re.compile(
    r"(?:calculate|compute|determine|evaluate|find) the "
    r"(?:(?P<percent>percent|percentage) )?"
    rf"(?P<direction>{'|'.join(sorted(_UP | _DOWN))})"
    rf"(?: in (?P<metric>{'|'.join(_UNITS)}))? from "
    rf"(?P<article>the )?(?P<start>{NAME})(?P<suffix> end)? to "
    rf"(?(article)the )(?P<finish>{NAME})(?(suffix) end)"
    rf"(?: (?:expressed )?as a percentage of (?P<reference>(?:the )?{NAME}(?: [A-Za-z]+){{0,2}}))?",
    _FLAGS,
)
_SCALE = re.compile(
    r"(?:write|save|store) the (?:percentage|result) on a scale of 0 to 100 "
    rf"to (?P<file>{PATH}) as a (?:bare number|number only)"
    r"(?P<places> (?:rounded )?to [0-9] decimal places?)?",
    _FLAGS,
)
_SKIP = _RESERVED | {
    "all",
    "both",
    "either",
    "each",
    "some",
    "using",
    "none",
    "in",
    "per",
    "except",
    "only",
    "the",
}


@dataclass(frozen=True)
class RelativeChange:
    reference: str
    comparison: str
    direction: str
    metric: str
    bounded: bool

    @property
    def kind(self):
        return "increase" if self.direction in _UP else "decrease"

    @property
    def formula(self):
        a, b = self.reference, self.comparison
        delta = f"{b} - {a}" if self.direction in _UP else f"{a} - {b}"
        return f"({delta}) / {a}"

    def accepts(self, unit):
        return unit == "%"

    def basis(self):
        return {
            "reference": self.reference,
            "comparison": self.comparison,
            "direction": self.direction,
            "quantity": self.metric or "compatible readings",
            "scale": "0 to 100" if self.bounded else "percent",
        }

    def confirms(self, fields, unit, answer):
        if (
            not self.accepts(unit)
            or fields.keys() != {self.reference, self.comparison}
            or self.direction not in _UP | _DOWN
            or answer < 0
            or (self.bounded and answer > 100)
        ):
            return False
        start, end = fields[self.reference], fields[self.comparison]
        if self.metric:
            if (
                self.metric not in _UNITS
                or exact_unit(start["unit"])[1] != exact_unit(_UNITS[self.metric])[1]
            ):
                return False
        # Check the end point by applying the claimed multiplier to the
        # original reading. This uses no subtraction of measured values.
        baseline = exact_convert(start["value"], start["unit"], end["unit"])
        observed = Fraction(end["value"])
        if baseline <= 0 or observed < 0:
            return False
        multiplier = 100 - answer if self.direction in _DOWN else 100 + answer
        return baseline * multiplier == 100 * observed


def relative(method, output):
    """Bind a complete instruction. Preserve destination and file authority."""
    if not method or not (match := _METHOD.fullmatch(method)):
        return None
    a, b = match["start"], match["finish"]
    metric = (match["metric"] or "").lower()
    base = match["reference"]
    names = {a.casefold(), b.casefold()}
    if len(names) != 2 or names & _SKIP:
        return None

    if not (match["percent"] or base):
        return None
    if base:
        # Keywords may vary in case. Named measurements must retain their
        # exact spelling in every role, including the denominator.
        reference = re.sub(r"^the ", "", base, flags=_FLAGS)
        subject, _, detail = reference.partition(" ")
        if subject != a or (detail and detail.lower() != metric):
            return None
    scale = _SCALE.fullmatch(output)
    if scale:
        output = f"Write the result in % to {scale['file']} as a bare number{scale['places'] or ''}"
    change = RelativeChange(a, b, match["direction"].lower(), metric, bool(scale))
    return change, output

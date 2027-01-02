"""Read a small, complete labelled record separately from the project index.

Every nonblank line must describe a scalar with a printed unit. A second
reader must resolve the same field, location, unit and exact value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from .checks.arithmetic import literal
from .evidence import exact_convert
from .scalar_syntax import UNIT

_RECORD = re.compile(
    r"(?P<label>[A-Za-z][A-Za-z_ -]{0,39}?)\s*[:=]\s*"
    r"(?P<number>[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[Ee][+-]?[0-9]{1,2})?)"
    rf"\s+(?P<unit>{UNIT})",
    re.ASCII,
)


@dataclass(frozen=True)
class Reading:
    label: str
    amount: Fraction
    unit: str

    def as_unit(self, target):
        return exact_convert(self.amount, self.unit, target)

    def matches(self, observed, path):
        return (
            observed["field"] == self.label.casefold()
            and not observed["match"]
            and not observed["issues"]
            and observed["files"] == [path]
            and observed["unit"] == self.unit
            and literal(observed["value"]) == self.amount
        )


def record(raw):
    if not 0 < len(raw) <= 2048:
        raise ValueError("review the complete measurement record")
    fields = []
    for text in raw.decode("utf-8-sig").splitlines():
        if not text.strip():
            continue
        if not (m := _RECORD.fullmatch(text.strip())):
            raise ValueError("review all text before using a measurement")
        fields.append(Reading(m["label"], literal(m["number"]), m["unit"]))
    if not fields:
        raise ValueError("missing measurements")
    return tuple(fields)

"""Read two short issue records independently of the source catalog.

The task must already have established the field, approval class and source
order. Compare raw readings before testing exact equality in canonical units.
Only parsed numeric values and recognized units may enter the review.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

from ..evidence import Dimension, describe, exact_unit
from .arithmetic import literal

_LINE = re.compile(r"([A-Za-z][A-Za-z0-9_]{0,39})[ \t]*[:=][ \t]*([^:=]+)")


@dataclass(frozen=True)
class Measurement:
    field: str
    number: Fraction
    unit: str
    canonical: Fraction
    dimension: Dimension
    standard: str

    @classmethod
    def from_record(cls, raw, status):
        if not raw or len(raw) > 16000:
            raise ValueError("expected one short record")
        lines = [x.strip() for x in raw.decode("utf-8-sig").splitlines() if x.strip()]
        if len(lines) != 2:
            raise ValueError("expected status and measurement only")
        fields = {}
        for text in lines:
            entry = _LINE.fullmatch(text)
            if not entry:
                raise ValueError("malformed record")
            fields[entry[1].lower()] = entry[2].strip()
        if fields.pop("status", "").casefold() != status or len(fields) != 1:
            raise ValueError("approval not established")
        field, value = fields.popitem()
        tokens = value.split(maxsplit=1)
        if len(tokens) != 2:
            raise ValueError("missing number or unit")
        numeric, unit = tokens
        amount = literal(numeric.replace("−", "-"))
        scale, dimensions, standard = exact_unit(unit)
        return cls(field, amount, unit, amount * scale, dimensions, standard)


@dataclass(frozen=True)
class Comparison:
    first: Measurement
    second: Measurement

    @classmethod
    def from_records(cls, blocks, rule):
        pair = cls(*(Measurement.from_record(blocks[path], rule.status) for path in rule.sources))
        a, b = pair.first, pair.second
        if (
            a.dimension != b.dimension
            or a.field != b.field
            or not rule.matches(a.field)
            or a.standard != b.standard
        ):
            raise ValueError("measurements not comparable")
        return pair

    @property
    def decision(self):
        return "open" if self.first.canonical == self.second.canonical else "withheld"

    def agrees(self, sources, readings):
        mapped = {r.source.path: r for r in readings}
        if len(readings) != len(mapped) or set(mapped) != set(sources):
            return False
        for path, item in zip(sources, (self.first, self.second), strict=True):
            entry = mapped[path]
            if (
                entry.value != item.number
                or entry.unit != item.unit
                or entry.field.casefold() != item.field
            ):
                return False
        return True

    def guide(self):
        a, b = self.first, self.second
        values = f"{describe(a.canonical)} {a.standard} and {describe(b.canonical)} {b.standard}"
        if len(values) > 320:
            return ""
        return f"In the order given, the two readings in common units are {values}. "

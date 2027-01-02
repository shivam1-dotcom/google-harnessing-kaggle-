"""Check the defining identity of a physical mean without the proposed formula.

A speed is a path average over elapsed time. A contact pressure is an
area average of normal traction. Equal dimensions alone establish neither
relationship. Only complete records with compatible named roles can bind.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import ClassVar

from ..evidence import exact_convert
from .relations import PhysicalRelation

ROLES = ("total", "extent", "mean")


@dataclass(frozen=True)
class MeanBalance(PhysicalRelation):
    """Reconstruct the total in coherent units for every choice of unknown."""

    method_hint: ClassVar[bool] = False
    missing: str = ""
    units: tuple[str, ...] = ()

    def amounts(self, facts):
        keys = dict(self.factors)
        if (
            self.missing not in ROLES
            or set(keys) != set(ROLES) - {self.missing}
            or len(set(keys.values())) != 2
            or self.target in keys.values()
        ):
            raise ValueError("unresolved physical roles")
        if any(facts[key].frame for key in keys.values()):
            raise ValueError("review directional values separately")
        return {
            role: exact_convert(facts[keys[role]].magnitude, facts[keys[role]].unit, unit)
            for role, unit in zip(ROLES, self.units, strict=True)
            if role != self.missing
        }

    def domain_error(self, facts):
        readings = self.amounts(facts)
        if any(n < 0 for n in readings.values()):
            return "Review the sign and direction before using a magnitude."
        if self.missing == "extent" and not all(readings.values()):
            return "Zero total or zero mean cannot establish a unique positive extent."
        if readings.get("extent") == 0:
            return "An average requires a positive interval, length, area or volume."
        return ""

    def expected(self, facts):
        values = self.amounts(facts)
        if self.missing == "total":
            return values["extent"] * values["mean"]
        return values["total"] / values["mean" if self.missing == "extent" else "extent"]

    def assess(self, facts):
        values = self.amounts(facts)
        q = facts[self.target]
        actual = exact_convert(q.magnitude, q.unit, self.unit)
        values[self.missing] = actual
        # Always check conservation, even when the proposed answer was a
        # quotient. Compare before rounding, including nonterminating ratios.
        ok = (
            values["extent"] > 0
            and values["mean"] >= 0
            and values["total"] == values["extent"] * values["mean"]
        )
        return ok, actual, self.expected(facts), "0"

    def variations(self, facts):
        yield from super().variations(facts)
        # Multiplying an idle reading by a scale cannot uncover a hard-coded
        # zero. Change the total or mean on two different backgrounds.
        for role, key in self.factors:
            if not facts[key].magnitude:
                for scale in (Fraction(1), Fraction(7, 9)):
                    variant = dict(facts)
                    for _, item in self.factors:
                        q = facts[item]
                        variant[item] = q.with_exact(
                            Fraction(1) if item == key else q.magnitude * scale
                        )
                    yield f"nonzero {role} on a changed background", variant

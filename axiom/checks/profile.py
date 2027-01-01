"""Check a uniform field or a linear load history by recovering its mean."""

from dataclasses import dataclass
from fractions import Fraction

from ..evidence import exact_convert
from .allocation import quantity_kind


@dataclass(frozen=True)
class Relation:
    rate: str
    span: str
    total: str
    label: str


TIME_RATES = {
    "power": Relation("W", "s", "J", "energy"),
    "input power": Relation("W", "s", "J", "output energy"),
    "current": Relation("A", "s", "A*s", "charge"),
    "mass flow rate": Relation("kg/s", "s", "kg", "mass"),
    "volumetric flow rate": Relation("m3/s", "s", "m3", "volume"),
    "speed": Relation("m/s", "s", "m", "distance"),
}

UNIFORM = {
    "depth": Relation("m", "m2", "m3", "volume"),
    "thickness": Relation("m", "m2", "m3", "volume"),
    "increase in depth": Relation("m", "m2", "m3", "increase in volume"),
    "normal pressure": Relation("Pa", "m2", "N", "force"),
    "mass per unit area": Relation("kg/m2", "m2", "kg", "mass"),
    "density": Relation("kg/m3", "m3", "kg", "mass"),
    "cross-sectional area": Relation("m2", "m", "m3", "volume"),
}
RULES = {**TIME_RATES, **UNIFORM}


@dataclass(frozen=True)
class Profile:
    role: str
    start: str
    span: str
    end: str = ""
    trend: str = ""
    percent: str = ""
    efficiency: str = ""

    @property
    def names(self):
        return tuple(x for x in (self.start, self.end, self.span, self.efficiency) if x)

    @property
    def kind(self):
        return RULES[self.role].label.replace(" ", "_")

    @property
    def formula(self):
        mean = f"({self.start} + {self.end}) / 2" if self.end else self.start
        scale = f" * {self.percent} / 100" if self.percent else ""
        if self.efficiency:
            scale += f" * {self.efficiency}"
        return f"{mean} * {self.span}{scale}"

    def basis(self):
        fixed = "is uniform" if self.role in UNIFORM else "is constant"
        shape = self.trend + " linearly" if self.end else fixed
        note = f"{self.role.capitalize()} {shape} over {self.span}."
        if self.efficiency or self.percent:
            note += " The efficiency is constant."
        return note + " Check the implied mean before rounding."

    def accepts(self, unit):
        target = RULES[self.role].total
        if target == "N":
            return unit in ("N", "kN", "MN", "lbf", "kip")
        return quantity_kind(target) is not None and quantity_kind(target) == quantity_kind(unit)

    def confirms(self, fields, unit, answer):
        law = RULES[self.role]
        if (
            not self.accepts(unit)
            or set(self.names) != fields.keys()
            or len({s.casefold() for s in self.names}) != len(self.names)
            or bool(self.end) != bool(self.trend)
            or self.end
            and self.role not in TIME_RATES
            or bool(self.percent) + bool(self.efficiency) != int(self.role == "input power")
        ):
            return False

        def value(name, base):
            row = fields[name]
            return exact_convert(row["value"], row["unit"], base)

        span = value(self.span, law.span)
        a = value(self.start, law.rate)
        b = value(self.end, law.rate) if self.end else a
        if span <= 0 or min(a, b) < 0 or (self.end and not self.direction(a, b)):
            return False
        if self.role in UNIFORM and a <= 0:
            return False
        yield_ratio = Fraction(1)
        if self.percent:
            yield_ratio = Fraction(self.percent) / 100
        if self.efficiency:
            if fields[self.efficiency]["unit"] != "%":
                return False
            yield_ratio = value(self.efficiency, "1")
        if not 0 < yield_ratio <= 1:
            return False
        # Reconstruct the unattenuated load per SI coordinate from the answer.
        # A straight profile balances about its mean, including a zero endpoint.
        implied = exact_convert(answer, unit, law.total) / yield_ratio / span
        return a - implied == implied - b

    def direction(self, a, b):
        return {
            "increases": a < b,
            "rises": a < b,
            "falls": a > b,
            "decreases": a > b,
            "changes": a != b,
            "varies": a != b,
        }.get(self.trend, False)

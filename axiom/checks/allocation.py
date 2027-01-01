"""An equal allocation must account for every observed input before rounding."""

from dataclasses import dataclass
from fractions import Fraction

from ..evidence import exact_convert

# These are additive magnitudes. Dimension equality alone would also allow
# pressure and temperature, or confuse a torque with an energy budget.
UNITS = {
    "length": "mm cm m km in ft",
    "area": "mm2 cm2 m2 ft2 ha",
    "volume": "mm3 cm3 m3 L mL",
    "mass": "g kg t",
    "time": "s min h",
    "energy": "J kJ Wh kWh MWh",
    "charge": "A*s Ah mAh kAh",
}
KINDS = {symbol: kind for kind, names in UNITS.items() for symbol in names.split()}


def quantity_kind(unit):
    return KINDS.get(unit.replace("²", "2").replace("³", "3"))


@dataclass(frozen=True)
class Allocation:
    incoming: tuple[str, ...]
    outgoing: tuple[str, ...]
    count: int
    measure: str
    kind = "share"

    @property
    def formula(self):
        left = " + ".join(self.incoming)
        losses = "".join(" - " + item for item in self.outgoing)
        return f"({left}{losses}) / {self.count}"

    def accepts(self, unit):
        return self.measure in UNITS and quantity_kind(unit) == self.measure

    def confirms(self, fields, unit, answer):
        """Balance the original stock against all distributions and losses."""
        names = self.incoming + self.outgoing
        if (
            not self.incoming
            or not self.accepts(unit)
            or type(self.count) is not int
            or not 2 <= self.count <= 9999
            or len(set(name.casefold() for name in names)) != len(names)
            or set(names) != fields.keys()
            or answer <= 0
        ):
            return False
        remaining = {}
        for name in names:
            field = fields[name]
            if not self.accepts(field["unit"]):
                return False
            amount = exact_convert(field["value"], field["unit"], unit)
            if amount < 0:
                return False
            remaining[name] = amount
        available = sum(remaining[k] for k in self.incoming)
        committed = sum(remaining[k] for k in self.outgoing)
        return available == committed + Fraction(answer) * self.count

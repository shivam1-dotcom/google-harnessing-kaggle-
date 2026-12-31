"""Balanced lagging exercise, projected voltage drop under the stated series model.

No implicit selection of this method, load factors, thermal data or standards.
Use total active power, line-to-line voltage and one-way conductor length.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import isqrt

FIELDS = {
    "phases": "1",
    "power": "W",
    "nominal": "V",
    "pf": "1",
    "current": "A",
    "length": "m",
    "r": "ohm/m",
    "x": "ohm/m",
    "drop": "V",
    "limit": "%",
    "ampacity": "A",
    "factor": "1",
}


@dataclass(frozen=True)
class Magnitude:
    """Nonnegative a + sqrt(b). Compare without rounding away limit violations."""

    a: Fraction
    b: Fraction

    def at_most(self, bound: Fraction) -> bool:
        available = bound - self.a
        return available >= 0 and self.b <= available**2

    def matches(self, reading: Fraction, tolerance: Fraction) -> bool:
        # For nonnegative values this is |y-x| <= tolerance * max(y,x).
        fraction = 1 - tolerance
        lower = reading * fraction - self.a
        return (lower <= 0 or lower**2 <= self.b) and self.at_most(reading / fraction)

    def __str__(self) -> str:
        n, d = isqrt(self.b.numerator), isqrt(self.b.denominator)
        if n * n == self.b.numerator and d * d == self.b.denominator:
            return str(self.a + Fraction(n, d))
        return (f"{self.a} + " if self.a else "") + f"sqrt({self.b})"


def predict(row: dict[str, Fraction]) -> tuple[Magnitude, Magnitude]:
    """Line current and projected drop from the independently supplied load."""
    p, v, f = row["power"], row["nominal"], row["pf"]
    r, x, length = row["r"], row["x"], row["length"]
    # Eliminate the reported current from the drop equation. Correlated
    # errors in line current and drop must not corroborate each other.
    scale = p / (v * f)
    amps = Magnitude(Fraction(0), scale**2 / 3)
    loss = Magnitude(length * p * r / v, (length * scale * x) ** 2 * (1 - f**2))
    return amps, loss


def verify(row: dict[str, Fraction], key: str, tolerance: Fraction, test) -> None:
    p, v, f = row["power"], row["nominal"], row["pf"]
    current, drop = row["current"], row["drop"]
    r, x, length = row["r"], row["x"], row["length"]
    if (
        row["phases"] != 3
        or min(p, current, drop, r, x, length, row["ampacity"]) < 0
        or v <= 0
        or not 0 < f <= 1
        or not 0 < row["factor"] <= 1
        or not 0 <= row["limit"] <= 100
    ):
        test(key + "/range", False, "out of range", "balanced three-phase lagging model")
        return

    amps, loss = predict(row)
    relative = f"{tolerance} relative"
    test(key + "/current", amps.matches(current, tolerance), current, amps, "A", relative)
    test(key + "/drop", loss.matches(drop, tolerance), drop, loss, "V", relative)

    for label, shown, exact, cap, unit in (
        ("derated", current, amps, row["ampacity"] * row["factor"], "A"),
        ("limit", drop, loss, v * row["limit"] / 100, "V"),
    ):
        test(
            key + "/" + label,
            shown <= cap and exact.at_most(cap),
            f"saved {shown}, computed {exact}",
            f"both <= {cap}",
            unit,
        )

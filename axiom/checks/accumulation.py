"""Independent increments for physical quantities under explicitly linear rates."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

# (independent quantity, signed rate, change in dependent quantity).
# A complete row must use one consistent triple after conversion to SI.
SIGNALS = frozenset(
    {
        ("s", "W", "J"),
        ("s", "kg/s", "kg"),
        ("s", "m3/s", "m3"),
        ("s", "m/s", "m"),
        ("s", "m/s2", "m/s"),
        ("m", "N", "J"),
        ("m", "N/m", "N"),
        ("m", "m2", "m3"),
        ("m2", "Pa", "N"),
    }
)


def segment[Scalar: (Decimal, Fraction)](
    x0: Scalar, x1: Scalar, rate0: Scalar, rate1: Scalar
) -> Scalar:
    """Exact midpoint quadrature on a linear segment, with signed endpoints."""
    if x0 >= x1:
        raise ValueError("independent coordinate is not strictly increasing")
    return (x1 - x0) * ((rate0 + rate1) / 2)

"""Vertical free-body reduction in one common frame, force up and couple CCW."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Actions:
    """Vertical resultant and moment about the left support, in N and N m."""

    force: Decimal
    moment: Decimal
    distance: Decimal
    force_scale: Decimal
    moment_scale: Decimal

    def reactions(self) -> tuple[Decimal, Decimal]:
        right = -self.moment / self.distance
        return -self.force - right, right


def reduce_loads(
    *,
    a: Decimal,
    b: Decimal,
    start: Decimal,
    end: Decimal,
    line_from: Decimal,
    line_to: Decimal,
    at: Decimal = Decimal(0),
    point: Decimal = Decimal(0),
    couple: Decimal = Decimal(0),
) -> Actions:
    """Integrate one signed linear segment and include a point force and a couple.

    Work about the support rather than the global origin. Keep the first
    moment when the distributed force integrates to zero. Splitting the ramp
    into endpoint triangles also provides cancellation-aware tolerance scales.
    """
    length = end - start
    if b <= a or length < 0 or (not length and (line_from or line_to)):
        raise ValueError("support order or load extent")
    f0, f1 = line_from * length / 2, line_to * length / 2
    m0 = f0 * (start - a + length / 3)
    m1 = f1 * (start - a + 2 * length / 3)
    mp = point * (at - a)
    return Actions(
        f0 + f1 + point,
        m0 + m1 + mp + couple,
        b - a,
        abs(f0) + abs(f1) + abs(point),
        abs(m0) + abs(m1) + abs(mp) + abs(couple),
    )

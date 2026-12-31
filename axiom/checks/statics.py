"""Vertical free-body reduction in one common frame, force up and couple CCW."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction


@dataclass(frozen=True)
class Actions[Scalar: (Decimal, Fraction)]:
    """Vertical resultant and moment about the left support, in N and N m."""

    force: Scalar
    moment: Scalar
    distance: Scalar
    force_scale: Scalar
    moment_scale: Scalar

    def reactions(self) -> tuple[Scalar, Scalar]:
        right = -self.moment / self.distance
        return -self.force - right, right


def reduce_loads[Scalar: (Decimal, Fraction)](
    *,
    a: Scalar,
    b: Scalar,
    start: Scalar,
    end: Scalar,
    line_from: Scalar,
    line_to: Scalar,
    at: Scalar | None = None,
    point: Scalar | None = None,
    couple: Scalar | None = None,
) -> Actions[Scalar]:
    """Integrate one signed linear segment and include a point force and a couple.

    Work about the support rather than the global origin. Keep the first
    moment when the distributed force integrates to zero. Splitting the ramp
    into endpoint triangles also provides cancellation-aware tolerance scales.
    """
    at = type(a)(0) if at is None else at
    point = type(a)(0) if point is None else point
    couple = type(a)(0) if couple is None else couple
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

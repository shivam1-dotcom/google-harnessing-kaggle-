"""Check a cumulative quantity against every sample of an explicit rate history."""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from itertools import pairwise

from ..evidence import exact_convert
from .accumulation import segment
from .relations import PhysicalRelation


def integrated(times, rates, linear):
    """Use midpoint quadrature or summation by parts in exact SI units."""
    if len(times) != len(rates) or len(rates) < 2 or any(r < 0 for r in rates):
        raise ValueError("use at least two complete, nonnegative rate readings")
    if linear:
        return sum(
            segment(x0, x1, y0, y1)
            for (x0, x1), (y0, y1) in zip(pairwise(times), pairwise(rates), strict=True)
        )
    # A step down in the rate at edge T contributes T times that drop.
    # The rate after the final edge is zero for the integral over the run.
    if any(dt <= 0 for dt in times):
        raise ValueError("each duration must be positive")
    elapsed = total = Fraction(0)
    for duration, (before, after) in zip(times, pairwise((*rates, 0)), strict=True):
        elapsed += duration
        total += elapsed * (before - after)
    return total


@dataclass(frozen=True)
class RateIntegral(PhysicalRelation):
    """Falsify a proposed method even when equal readings mask omitted terms."""

    rate_unit: str = field(kw_only=True)
    linear: bool = field(kw_only=True)

    def columns(self, facts):
        def value(key, label):
            q = facts[key]
            return exact_convert(q.magnitude, q.unit, label)

        t = [value(k, "s") for _, k in self.factors[::2]]
        r = [value(k, self.rate_unit) for _, k in self.factors[1::2]]
        return t, r

    def expected(self, facts):
        return integrated(*self.columns(facts), self.linear)

    def domain_error(self, facts):
        try:
            self.expected(facts)
        except ValueError as exc:
            return str(exc)
        return ""

    def assess(self, facts):
        q = facts[self.target]
        seen = exact_convert(q.magnitude, q.unit, self.unit)
        expected = self.expected(facts)
        return seen == expected, seen, expected, "0"

    def variations(self, facts):
        # A small multiplicative change can invert closely spaced samples.
        # Move a timestamp strictly inside an adjacent gap instead. Moving
        # a zero rate to a nonzero one also exposes a missing idle interval.
        keys = [key for _, key in self.factors]
        for i in range(0, len(keys), 2):
            stamp, rate = keys[i : i + 2]
            x, y = facts[stamp], facts[rate]
            if self.linear:
                other = facts[keys[i + 2 if i + 2 < len(keys) else i - 2]]
                neighbour = exact_convert(other.magnitude, other.unit, x.unit)
                shifted = x.magnitude + (neighbour - x.magnitude) / 4
            else:
                shifted = x.magnitude * Fraction(5, 4)
            active = y.magnitude * Fraction(7, 6) if y.magnitude else Fraction(1)
            tx = x.with_exact(shifted)
            ry = y.with_exact(active)
            yield f"a rate change at row {i // 2 + 1}", {**facts, rate: ry}
            yield f"a time change at row {i // 2 + 1}", {**facts, stamp: tx}
            yield f"a joint change at row {i // 2 + 1}", {**facts, stamp: tx, rate: ry}
            if self.linear and 0 < i < len(keys) - 2:
                # A middle timestamp interacts with its neighbours' rates,
                # even though its own rate weight is independent of it.
                for adjacent in (keys[i - 1], keys[i + 3]):
                    q = facts[adjacent]
                    moved = q.magnitude * Fraction(7, 6) if q.magnitude else Fraction(1)
                    yield (
                        f"a changed gap and adjacent reading at row {i // 2 + 1}",
                        {**facts, stamp: tx, adjacent: q.with_exact(moved)},
                    )

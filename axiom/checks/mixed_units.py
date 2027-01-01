"""Check an explicitly printed sum such as 4 min 15.5 s in two ways.

Only plain labelled records opt in. Unit expressions, tables and document
extractions retain their own syntax. Never guess whether a space denotes
a sum when an operator, sign, qualifier or unit is missing.
"""

from __future__ import annotations

import re
from decimal import Context, Decimal
from fractions import Fraction

from ..evidence import exact_convert

# Integral denominations within a system, independent of the SI unit table.
_SYSTEMS = (
    {"h": 3600, "min": 60, "s": 1},
    {"ft": 12, "in": 1},
    {"km": 1000000, "m": 1000, "cm": 10, "mm": 1},
    {"t": 1000000, "kg": 1000, "g": 1},
    {"L": 1000, "mL": 1},
)
_FIRST = re.compile(r"[A-Za-z]+[ \t]+[0-9]")
_INTEGER = re.compile(r"[0-9]{1,24}")
_LAST = re.compile(r"[0-9]{1,24}(?:\.[0-9]{1,18})?")


def combine(first: str, rest: str) -> tuple[Decimal, str, str] | None:
    """Keep the smallest printed unit and the original component spelling."""
    if not _FIRST.match(rest):
        return None
    words = [first, *re.split("[ \t]+", rest)]
    numbers, units = words[::2], words[1::2]
    if not (
        2 <= len(numbers) == len(units) <= 4
        and all(_INTEGER.fullmatch(v) for v in numbers[:-1])
        and _LAST.fullmatch(numbers[-1])
    ):
        raise ValueError("expected whole components with one optional final fraction")
    system = next((row for row in _SYSTEMS if all(u in row for u in units)), None)
    if system is None:
        raise ValueError("incompatible mixed units")
    # Read left to right like a clock. A subordinate part must be a
    # remainder in its own unit. Malformed values need a manual decision.
    total = Fraction(int(first))
    for previous, current, value in zip(units[:-1], units[1:], numbers[1:], strict=True):
        radix, remainder = divmod(system[previous], system[current])
        part = Fraction(Decimal(value))
        if remainder or radix <= 1 or part >= radix:
            raise ValueError("mixed units must decrease with no carry")
        total = total * radix + part
    # Second path. Convert each term through the dimensional catalogue
    # separately, including the first, before adding any of them together.
    target = units[-1]
    independent = sum(exact_convert(q, u, target) for q, u in zip(numbers, units, strict=True))
    if total != independent:
        raise ValueError("component conversions disagree")
    # 24 digits, at most six orders of scale and 18 decimal places.
    value = Context(prec=48).divide(Decimal(total.numerator), Decimal(total.denominator))
    if Fraction(value) != total:
        raise ValueError("inexact mixed measurement")
    return value, target, first + " " + rest

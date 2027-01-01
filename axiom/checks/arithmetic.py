"""Recalculate one requested expression directly from the selected measurements.

Parse the original spelling, before the worker binds internal graph aliases.
This checks expression parsing, binding, evaluation and display. Both routes
share the source selection and unit registry. No separate claim is made about
the physical law or the choice of measurements.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction
from math import isqrt

from ..evidence import ZERO, Dimension, exact_unit

_NUMBER = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?"
_TOKEN = re.compile(rf"{_NUMBER}|[A-Za-z][A-Za-z0-9_]*|\*\*|[-+*/()]")
_PRECEDENCE = {"+": 1, "-": 1, "*": 2, "/": 2, "**": 4}


def literal(token: str) -> Fraction:
    if len(token) > 128 or not re.fullmatch(rf"[+-]?{_NUMBER}", token):
        raise ValueError("expected a decimal measurement")
    return Fraction(token)


@dataclass(frozen=True, slots=True)
class Term:
    value: Fraction
    dimensions: Dimension = ZERO

    def __post_init__(self):
        if max(abs(self.value.numerator).bit_length(), self.value.denominator.bit_length()) > 4096:
            raise ValueError("excessive precision")

    def combine(self, op: str, right: Term) -> Term:
        x, y = self.value, right.value
        if op in ("+", "-"):
            if self.dimensions != right.dimensions:
                raise ValueError("incompatible summands")
            return Term(x + y if op == "+" else x - y, self.dimensions)
        if op == "**":
            if right.dimensions != ZERO or y.denominator != 1 or abs(y) > 4 or (not x and y <= 0):
                raise ValueError("invalid power")
            return Term(x ** int(y), tuple(int(y) * d for d in self.dimensions))
        if op not in ("*", "/") or (op == "/" and not y):
            raise ValueError("invalid product or division")
        sign = 1 if op == "*" else -1
        return Term(
            x * y if sign == 1 else x / y,
            tuple(a + sign * b for a, b in zip(self.dimensions, right.dimensions, strict=True)),
        )


def recalculate(formula: str, fields: dict, target: str, *, root_places: int | None = None) -> Fraction:
    """Resolve the labels in a scalar review before reading its expression."""
    if not 0 < len(formula) <= 512 or not 1 <= len(fields) <= 8:
        raise ValueError("unsupported expression size")
    if not all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", key) for key in fields):
        raise ValueError("invalid measurement name")
    values = {name: (literal(f["value"]), f["unit"]) for name, f in fields.items()}
    return evaluate_terms(formula, values, target, limit=128, root_places=root_places)


def reported_root(square: Fraction, places: int) -> Fraction:
    """Find the first display bin whose upper boundary contains the root.

    Work with the squared boundaries. Ties belong to even bins. This uses
    neither the forward integer-root computation nor a decimal estimate.
    """
    if square < 0 or type(places) is not int or not 0 <= places <= 9:
        raise ValueError("invalid reported square root")
    steps = 10**places
    numerator = square.numerator * (2 * steps) ** 2
    denominator = square.denominator
    lo, hi = 0, 1 << (((numerator // denominator).bit_length() + 1) // 2)
    while lo < hi:
        middle = (lo + hi) // 2
        edge = (2 * middle + 1) ** 2 * denominator
        if numerator < edge or (numerator == edge and middle % 2 == 0):
            hi = middle
        else:
            lo = middle + 1
    return Fraction(lo, steps)


def evaluate_terms(
    formula: str,
    values: dict[str, tuple[Fraction, str]],
    target: str,
    *,
    limit=512,
    root_places: int | None = None,
) -> Fraction:
    """Use precedence climbing and exact SI values instead of the plan's AST.

    A calculated input may be an exact ratio whose decimal display is rounded.
    """
    factor, expected, _ = exact_unit(target)
    result, used = _parse(formula, values, limit, report=(factor, expected, root_places))
    if used != values.keys() or result.dimensions != expected:
        raise ValueError("incomplete or inconsistent expression")
    return result.value / factor


def balanced(left: str, right: str, values: dict[str, tuple[Fraction, str]], unknown: str) -> bool:
    """Substitute the exact answer and prove uniqueness along its single path.

    Keep each side in SI with its dimensions. Dividing one side by the other
    to check a ratio of one would lose valid balances with zero on both sides.
    """
    if unknown not in values or not 2 <= len(values) <= 9:
        return False
    a, used_a = _parse(left, values, 128, unknown=unknown)
    b, used_b = _parse(right, values, 128, unknown=unknown)
    return a == b and unknown in used_a ^ used_b and used_a | used_b == values.keys()


def _parse(formula, values, limit, *, report=None, unknown=None):
    if not 0 < len(formula) <= 512 or not 1 <= len(values) <= 100:
        raise ValueError("unsupported expression size")
    if not all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,47}", key) for key in values):
        raise ValueError("invalid input name")
    tokens = []
    pos = 0
    nesting = 0
    while pos < len(formula):
        if formula[pos] in " \t" or (nesting > 0 and formula[pos] in "\r\n"):
            pos += 1
            continue
        part = _TOKEN.match(formula, pos)
        if part is None or len(tokens) >= limit:
            raise ValueError("invalid arithmetic token")
        tokens.append(part[0])
        nesting += (part[0] == "(") - (part[0] == ")")
        pos = part.end()
    tokens.append("")
    outer = -1
    if report is not None and report[2] is not None:
        factor, expected, root_places = report
        outer = 0
        while tokens[outer] == "(":
            outer += 1
        if tokens[outer : outer + 2] != ["sqrt", "("]:
            raise ValueError("expected an outer square root")
    used = set()
    index = 0

    def parse(minimum: int) -> Term:
        nonlocal index
        initial = unknown in used
        report = index == outer
        token = tokens[index]
        index += 1
        radical = token == "sqrt" and tokens[index] == "("
        if token == "(" or radical:
            if radical:
                if "sqrt" in values:
                    raise ValueError("ambiguous root")
                index += 1
            left = parse(1)
            if tokens[index] != ")":
                raise ValueError("unclosed expression")
            index += 1
            if report:
                if tokens[index:] != [")"] * outer + [""] or left.dimensions != tuple(
                    2 * d for d in expected
                ):
                    raise ValueError("expected only a final square root with matching units")
                amount = reported_root(left.value / (factor * factor), root_places)
                left = Term(amount * factor, expected)
            elif radical:
                if not initial and unknown in used:
                    raise ValueError("cannot certify an unknown under a root")
                # Test the integer product, since sqrt(n/d) = sqrt(n*d)/d.
                product = left.value.numerator * left.value.denominator
                root = isqrt(product)
                dimensions = tuple(d // 2 for d in left.dimensions)
                if root**2 != product or tuple(d * 2 for d in dimensions) != left.dimensions:
                    raise ValueError("square root is not an exact quantity")
                left = Term(Fraction(root, left.value.denominator), dimensions)
        elif token in ("+", "-"):
            operand = parse(3)
            left = operand if token == "+" else Term(-operand.value, operand.dimensions)
        elif token in values:
            if token == unknown and token in used:
                raise ValueError("repeated unknown")
            used.add(token)
            value, unit = values[token]
            scale, dimensions, _ = exact_unit(unit)
            left = Term(value * scale, dimensions)
        else:
            left = Term(literal(token))
        while (power := _PRECEDENCE.get(tokens[index], 0)) >= minimum:
            op = tokens[index]
            index += 1
            # Powers associate to the right, other operations to the left.
            preceding = unknown in used
            right = parse(power if op == "**" else power + 1)
            if not initial and unknown in used:
                # Each step containing the unknown must be one-to-one on its
                # domain. Translation and sign changes always are. Both the
                # multiplier and the numerator of a reciprocal must be nonzero.
                if op == "**" or (op == "*" and not (right if preceding else left).value):
                    raise ValueError("non-invertible factor or power")
                if op == "/" and not preceding and not left.value:
                    raise ValueError("zero numerator hides the denominator")
            left = left.combine(op, right)
        return left

    result = parse(1)
    if tokens[index]:
        raise ValueError("incomplete or inconsistent expression")
    return result, used


def display_value(value: Fraction, places: int | None) -> Fraction:
    """Round the exact ratio to nearest, resolving half steps to the even digit."""
    if places is None:
        return value
    if type(places) is not int or not 0 <= places <= 9:
        raise ValueError("invalid precision")
    scale = 10**places
    whole, rest = divmod(value.numerator * scale, value.denominator)
    if 2 * rest > value.denominator or (2 * rest == value.denominator and whole % 2):
        whole += 1
    return Fraction(whole, scale)

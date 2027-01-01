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


def recalculate(formula: str, fields: dict, target: str) -> Fraction:
    """Resolve the labels in a scalar review before reading its expression."""
    if not 0 < len(formula) <= 512 or not 1 <= len(fields) <= 8:
        raise ValueError("unsupported expression size")
    if not all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", key) for key in fields):
        raise ValueError("invalid measurement name")
    values = {name: (literal(f["value"]), f["unit"]) for name, f in fields.items()}
    return evaluate_terms(formula, values, target, limit=128)


def evaluate_terms(
    formula: str, values: dict[str, tuple[Fraction, str]], target: str, *, limit=512
) -> Fraction:
    """Use precedence climbing and exact SI values instead of the plan's AST.

    A calculated input may be an exact ratio whose decimal display is rounded.
    """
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
    used = set()
    index = 0

    def parse(minimum: int) -> Term:
        nonlocal index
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
            if radical:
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
            right = parse(power if op == "**" else power + 1)
            left = left.combine(op, right)
        return left

    result = parse(1)
    factor, expected, _ = exact_unit(target)
    if tokens[index] or used != values.keys() or result.dimensions != expected:
        raise ValueError("incomplete or inconsistent expression")
    return result.value / factor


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

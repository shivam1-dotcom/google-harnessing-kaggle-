"""Recompute selected, typed Excel cells without calculating or running the workbook."""

from __future__ import annotations

import re
from decimal import Decimal
from time import perf_counter

from ..evidence import Quantity, evaluate, number
from . import Check, State, compare, result
from .sources import MAX_CELLS, Formula

ADDRESS = re.compile(r"\$?[A-Z]{1,3}\$?[1-9]\d{0,6}")
NUMERIC = re.compile(r"(?:\d+(?:\.\d*)?|\.\d+)(?:E[+-]?\d+)?")
Position = tuple[int, int]


class Broken(ValueError):
    """An actual violated obligation, distinct from an unsupported formula."""


def address(text: str) -> Position:
    from openpyxl.utils.cell import coordinate_to_tuple

    if not isinstance(text, str) or not ADDRESS.fullmatch(text.upper()):
        raise ValueError("use a single same-sheet A1 reference")
    return coordinate_to_tuple(text.upper().replace("$", ""))


def tokens(text):
    from openpyxl.formula.tokenizer import Tokenizer, TokenizerError

    if not isinstance(text, str) or len(text) > 512 or not text.startswith("="):
        raise ValueError("expected a bounded Excel expression")
    try:
        parts = []
        for token in Tokenizer(text).items:
            if token.type == "WHITE-SPACE":
                continue
            item = token.value.upper()
            if token.subtype == "RANGE":
                for ref in item.split(":"):
                    address(ref)
                item = item.replace("$", "")
            parts.append((token.type, token.subtype, item))
    except TokenizerError as exc:
        raise ValueError("unsupported Excel syntax") from exc
    if not 1 <= len(parts) <= 96:
        raise ValueError("formula length")
    return parts


class Sheet:
    def __init__(self, rows):
        self.rows = rows
        self.values: dict[Position, Decimal] = {}
        self.stack: set[Position] = set()
        self.fuel = 2 * MAX_CELLS

    def cell(self, at: Position):
        row, col = at
        return self.rows[row - 1][col - 1]

    def value(self, at: Position) -> Decimal:
        self.fuel -= 1
        if self.fuel < 0 or len(self.stack) > 32:
            raise ValueError("dependency budget")
        if at in self.stack:
            raise Broken("circular cell reference")
        if at in self.values:
            return self.values[at]
        value = self.cell(at)
        if isinstance(value, Formula):
            self.stack.add(at)
            try:
                out = self.calculate(value)
            finally:
                self.stack.remove(at)
        elif type(value) in (float, int, Decimal):
            out = number(value)
        else:
            # A range containing text such as "10" must not be credited with
            # a contribution of ten. Numeric obligations require numeric cells.
            raise Broken("missing, nonnumeric or error cell in required calculation")
        self.values[at] = out
        return out

    def total(self, ref: str) -> Decimal:
        lo, hi = map(address, ref.split(":"))
        a, b = lo
        c, d = hi
        if c < a or d < b or (c - a + 1) * (d - b + 1) > MAX_CELLS:
            raise ValueError("unsupported range")
        return number(sum(self.value((r, col)) for r in range(a, c + 1) for col in range(b, d + 1)))

    def calculate(self, text: str) -> Decimal:
        """Translate a closed list of Excel tokens into the safe arithmetic evaluator."""
        parts = tokens(text)
        atoms = {}
        expr = []
        i = 0
        while i < len(parts):
            kind, sub, value = parts[i]
            i += 1
            if (kind in {"OPERATOR-INFIX", "OPERATOR-PREFIX"} and value in {"+", "-", "*", "/"}) or (
                kind == "PAREN" and value in {"(", ")"}
            ):
                expr.append(value)
                continue
            if kind == "OPERAND" and sub == "RANGE" and ":" not in value:
                amount = self.value(address(value))
            elif kind == "OPERAND" and sub == "NUMBER" and NUMERIC.fullmatch(value):
                amount = number(value)
            elif kind == "OPERAND" and sub == "ERROR":
                raise Broken("worksheet contains an error reference")
            elif (
                (kind, sub, value) == ("FUNC", "OPEN", "SUM(")
                and i + 1 < len(parts)
                and parts[i][:2] == ("OPERAND", "RANGE")
                and parts[i + 1] == ("FUNC", "CLOSE", ")")
            ):
                amount = self.total(parts[i][2])
                i += 2
            else:
                raise ValueError("unsupported function or operand")
            symbol = f"v{len(atoms)}"
            atoms[symbol] = Quantity(symbol, amount, "1", "1", kind="observed")
            expr.append(symbol)
        try:
            return evaluate(" ".join(expr), atoms, "1")
        except ValueError as exc:
            if str(exc) == "zero denominator":
                raise Broken("zero denominator") from exc
            raise


def check_formulas(path: str, rows: list[list], formulas: dict) -> list[Check]:
    if not isinstance(formulas, dict) or not 1 <= len(formulas) <= 128:
        raise ValueError("unsupported number of formula obligations")
    sheet = Sheet(rows)
    checks = []
    seen = set()
    for cell, spec in formulas.items():
        key = "file/" + path + "/formula/" + str(cell)
        meta = {"outputs": (path,), "start": perf_counter()}
        try:
            if not isinstance(spec, dict) or set(spec) - {"value", "expression", "range", "tolerance"}:
                raise ValueError("invalid formula obligations")
            if ("expression" in spec) == ("range" in spec):
                raise ValueError("supply one expression or one range")
            tolerance = number(spec.get("tolerance", 0))
            expected_value = number(spec["value"])
            target = address(cell)
            if tolerance < 0 or target in seen:
                raise ValueError("ambiguous obligation")
            seen.add(target)
            expected = spec["expression"] if "expression" in spec else f"=SUM({spec['range']})"
            expected_tokens = tokens(expected)
            actual = sheet.cell(target)
            if not isinstance(actual, Formula):
                raise Broken("literal cell in place of a required formula")
            if tokens(actual) != expected_tokens:
                checks.append(result(key, State.FAIL, actual, expected, **meta))
                continue
            amount = sheet.value(target)
            checks.append(
                compare(
                    key,
                    abs(amount - expected_value) <= tolerance,
                    amount,
                    expected_value,
                    tolerance=str(tolerance),
                    **meta,
                )
            )
        except Broken as exc:
            checks.append(result(key, State.FAIL, str(exc), "valid numeric dependency chain", **meta))
        except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, ImportError) as exc:
            checks.append(
                result(
                    key,
                    State.UNKNOWN,
                    type(exc).__name__,
                    "supported bounded same-sheet arithmetic",
                    **meta,
                )
            )
    return checks

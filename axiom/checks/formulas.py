"""Recompute selected, typed Excel cells without calculating or running the workbook."""

from __future__ import annotations

import ast
import math
import operator
import re
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from time import perf_counter

from ..evidence import bounded_ratio, describe, expression, number, within
from . import Check, State, compare, result
from .sources import MAX_CELLS, Formula, sheet_rows

ADDRESS = re.compile(r"\$?[A-Z]{1,3}\$?[1-9]\d{0,6}")
NUMERIC = re.compile(r"(?:\d+(?:\.\d*)?|\.\d+)(?:E[+-]?\d+)?")
Position = tuple[int, int]
Cell = tuple[str, int, int]
Reference = tuple[str, Position, Position | None]
QUALIFIED = re.compile(
    r"(?:(?P<title>'(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_.]*)!)?"
    r"(?P<start>[\$A-Za-z0-9]+)(?::(?P<end>[\$A-Za-z0-9]+))?"
)


class Broken(ValueError):
    """An actual violated obligation, distinct from an unsupported formula."""


def address(text: str) -> Position:
    from openpyxl.utils.cell import coordinate_to_tuple

    if not isinstance(text, str) or not text.isascii() or not ADDRESS.fullmatch(text.upper()):
        raise ValueError("use a single A1 reference")
    row, col = coordinate_to_tuple(text.upper().replace("$", ""))
    if row > 1_048_576 or col > 16_384:
        raise ValueError("outside workbook grid")
    return row, col


def sheet_key(name: str) -> str:
    # Do not equate distinct non-ASCII titles via lossy case folding.
    return name.upper() if name.isascii() else name


def reference(text: str) -> Reference:
    match = QUALIFIED.fullmatch(text)
    if not match:
        raise ValueError("unsupported worksheet reference")
    title, start, end = match.groups()
    if title:
        if title.startswith("'"):
            title = title[1:-1].replace("''", "'")
        if (
            not 1 <= len(title) <= 31
            or re.search(r"[\x00-\x1f\[\]:\\/*?]", title)
            or title.startswith("'")
            or title.endswith("'")
        ):
            raise ValueError("expected one internal worksheet")
    return sheet_key(title or ""), address(start), address(end) if end else None


def tokens(text):
    from openpyxl.formula.tokenizer import Tokenizer, TokenizerError

    if not isinstance(text, str) or len(text) > 512 or not text.startswith("="):
        raise ValueError("expected a bounded Excel expression")
    try:
        parts = []
        for token in Tokenizer(text).items:
            if token.type == "WHITE-SPACE":
                continue
            item = reference(token.value) if token.subtype == "RANGE" else token.value.upper()
            parts.append((token.type, token.subtype, item))
    except TokenizerError as exc:
        raise ValueError("unsupported Excel syntax") from exc
    if not 1 <= len(parts) <= 96:
        raise ValueError("formula length")
    return parts


OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


@dataclass(frozen=True, slots=True)
class CellValue:
    """Keep the mathematical value and a separate binary64 sensitivity check.

    Neither a displayed decimal nor a cached answer becomes an input to the
    next cell. The floating calculation is a warning about reproducibility,
    not an assertion about a particular spreadsheet application's algorithm.
    """

    exact: Fraction
    floating: float | None

    @classmethod
    def literal(cls, value):
        d = number(value)
        return cls(Fraction(d), float(d))

    def agrees(self, wanted, tolerance) -> bool | None:
        if not within(self.exact, wanted, tolerance):
            return False
        if self.floating is None or not math.isfinite(self.floating):
            return None
        return True if within(Decimal(str(self.floating)), wanted, tolerance) else None


def arithmetic(tree, atoms):
    """Evaluate only generated operand names and the four permitted operations."""
    match tree:
        case ast.Name(id=name):
            return atoms[name]
        case ast.UnaryOp(operand=a, op=op):
            v = arithmetic(a, atoms)
            if isinstance(op, ast.USub):
                return CellValue(-v.exact, None if v.floating is None else -v.floating)
            return v
        case ast.BinOp(left=a, right=b, op=op) if type(op) in OPS:
            x, y = arithmetic(a, atoms), arithmetic(b, atoms)
            divide = isinstance(op, ast.Div)
            if divide and not y.exact:
                raise Broken("zero denominator")
            apply = OPS[type(op)]
            exact = bounded_ratio(apply(x.exact, y.exact))
            # A denominator that vanishes only in binary64 is not proof of a
            # mathematical singularity. Keep the two paths separate.
            approx = None
            if x.floating is not None and y.floating is not None and not (divide and not y.floating):
                approx = apply(x.floating, y.floating)
            return CellValue(exact, approx)
        case _:
            raise ValueError("unsupported worksheet operation")


class Sheet:
    """Bounded evaluation of one set of obligations in a single workbook."""

    def __init__(self, rows, title="", workbook=None):
        self.home = sheet_key(title)
        self.views = {self.home: rows}
        self.available = {}
        self.remaining = MAX_CELLS - sum(map(len, rows))
        if workbook is not None:
            for ws in workbook.worksheets:
                name = sheet_key(ws.title)
                if name in self.available:
                    raise ValueError("unsupported duplicate sheet names")
                self.available[name] = ws
        self.values: dict[Cell, CellValue] = {}
        self.stack: set[Cell] = set()
        self.fuel = 2 * MAX_CELLS

    def cell(self, at: Cell):
        name, row, col = at
        if name not in self.views:
            # Never read files outside the archive or repeat a failed load.
            if self.remaining <= 0 or name not in self.available:
                raise ValueError("unavailable worksheet or dependency budget")
            rows = sheet_rows(self.available.pop(name))
            self.remaining -= sum(map(len, rows))
            if self.remaining < 0:
                raise ValueError("combined worksheet budget")
            self.views[name] = rows
        return self.views[name][row - 1][col - 1]

    def value(self, at: Cell) -> CellValue:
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
                out = self.calculate(value, at[0])
            finally:
                self.stack.remove(at)
        elif type(value) in (float, int, Decimal):
            out = CellValue.literal(value)
        else:
            # A range containing text such as "10" must not be credited with
            # a contribution of ten. Numeric obligations require numeric cells.
            raise Broken("missing, nonnumeric or error cell in required calculation")
        self.values[at] = out
        return out

    def total(self, ref: Reference, current: str) -> CellValue:
        title, lo, hi = ref
        if hi is None:
            raise ValueError("expected a rectangular range")
        a, b = lo
        c, d = hi
        if c < a or d < b or (c - a + 1) * (d - b + 1) > MAX_CELLS:
            raise ValueError("unsupported range")
        exact = Fraction()
        approx = 0.0
        for r in range(a, c + 1):
            for col in range(b, d + 1):
                value = self.value((title or current, r, col))
                exact = bounded_ratio(exact + value.exact, partial_sum=True)
                approx = None if approx is None or value.floating is None else approx + value.floating
        return CellValue(bounded_ratio(exact), approx)

    def calculate(self, text: str, current: str) -> CellValue:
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
            if kind == "OPERAND" and sub == "RANGE" and value[2] is None:
                amount = self.value((value[0] or current, *value[1]))
            elif kind == "OPERAND" and sub == "NUMBER" and NUMERIC.fullmatch(value):
                amount = CellValue.literal(value)
            elif kind == "OPERAND" and sub == "ERROR":
                raise Broken("worksheet contains an error reference")
            elif (
                (kind, sub, value) == ("FUNC", "OPEN", "SUM(")
                and i + 1 < len(parts)
                and parts[i][:2] == ("OPERAND", "RANGE")
                and parts[i + 1] == ("FUNC", "CLOSE", ")")
            ):
                amount = self.total(parts[i][2], current)
                i += 2
            else:
                raise ValueError("unsupported function or operand")
            symbol = f"v{len(atoms)}"
            atoms[symbol] = amount
            expr.append(symbol)
        return arithmetic(expression(" ".join(expr))[0], atoms)


def check_formulas(
    path: str, rows: list[list], formulas: dict, *, title: str = "", workbook=None
) -> list[Check]:
    if not isinstance(formulas, dict) or not 1 <= len(formulas) <= 128:
        raise ValueError("unsupported number of formula obligations")
    sheet = Sheet(rows, title, workbook)
    checks = []
    seen = set()
    for cell, spec in formulas.items():
        key = "file/" + path + "/formula/" + (title + "!" if title else "") + str(cell)
        meta = {"outputs": (path,), "start": perf_counter()}
        try:
            if not isinstance(spec, dict) or set(spec) - {"value", "expression", "range", "tolerance"}:
                raise ValueError("invalid formula obligations")
            if ("expression" in spec) == ("range" in spec):
                raise ValueError("supply one expression or one range")
            # A generated 1e-12 relative tolerance on a 1e-90 input can be
            # smaller than the lowest supported measurement.
            tolerance = number(spec.get("tolerance", 0), min_exponent=-102)
            expected_value = number(spec["value"])
            target = (sheet.home, *address(cell))
            if title:
                meta["evidence"] = (f"{path}#{title}!{cell}",)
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
            agrees = amount.agrees(expected_value, tolerance)
            if agrees is None:
                estimate = "an undefined result" if amount.floating is None else str(amount.floating)
                meta["reason"] = (
                    f"Exact arithmetic agrees but binary64 gives {estimate}. "
                    "Check numerical stability, units and the required tolerance."
                )
            checks.append(
                compare(
                    key,
                    agrees,
                    describe(amount.exact),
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
                    "supported bounded internal workbook arithmetic",
                    **meta,
                )
            )
    return checks

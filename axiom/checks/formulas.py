"""Recompute selected, typed Excel cells without calculating or running the workbook."""

from __future__ import annotations

import math
import operator
import re
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from time import perf_counter

from ..evidence import bounded_ratio, describe, number, within
from . import Check, State, compare, result
from .saved_results import SavedResults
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
    # Tokenizer discards a newline even inside a number or address.
    # Preserve token boundaries in wrapped expressions without rewriting
    # the name inside a quoted worksheet reference.
    if re.search(r"[\x00-\x1f]", text):
        if "'" in text or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
            raise ValueError("unsupported control character in formula")
        text = re.sub(r"[\t\r\n]", " ", text)
    try:
        parts = []
        for token in Tokenizer(text).items:
            if token.type == "WHITE-SPACE":
                continue
            if token.subtype == "RANGE":
                item = reference(token.value)
            elif token.value.isascii():
                item = token.value.upper()
            else:
                # Unicode sheet titles are allowed in reference(). Other
                # tokens must not become valid functions by case folding.
                raise ValueError("expected ASCII formula token")
            parts.append((token.type, token.subtype, item))
    except TokenizerError as exc:
        raise ValueError("unsupported Excel syntax") from exc
    if not 1 <= len(parts) <= 96:
        raise ValueError("formula length")
    return parts


_OPERATIONS = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv}
# Excel puts negation before percent and percent before powers. Operators
# of equal precedence, including successive powers, go left to right.
_PRECEDENCE = {"+": 1, "-": 1, "*": 2, "/": 2, "^": 3, "neg": 5, "pos": 5}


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


def _unary(op: str, arg: CellValue) -> CellValue:
    n, estimate = arg.exact, arg.floating
    if op == "SQRT(":
        if n < 0:
            raise Broken("negative square root")
        a, b = math.isqrt(n.numerator), math.isqrt(n.denominator)
        if a * a != n.numerator or b * b != n.denominator:
            raise ValueError("non-rational worksheet root")
        exact = Fraction(a, b)
        floating = math.sqrt(estimate) if estimate is not None and estimate >= 0 else None
    else:
        fn = {"neg": operator.neg, "pos": operator.pos, "ABS(": abs, "%": lambda v: v / 100}[op]
        exact = fn(n)
        floating = None if estimate is None else fn(estimate)
    return CellValue(bounded_ratio(exact), floating)


def _combine(op: str, left: CellValue, right: CellValue) -> CellValue:
    a, b = left.exact, right.exact
    x, y = left.floating, right.floating
    if op == "^":
        if b.denominator != 1 or abs(b) > 12 or not (a or b):
            raise ValueError("expected a bounded, defined integer power")
        if not a and b < 0:
            raise Broken("zero denominator")
        exact = a ** int(b)
        estimate = None
        # A lost bit in a calculated exponent changes the operation itself.
        if x is not None and y == b and (x or b >= 0):
            try:
                estimate = x ** int(b)
            except OverflowError:
                pass
    else:
        if op == "/" and not b:
            raise Broken("zero denominator")
        fn = _OPERATIONS[op]
        exact = fn(a, b)
        estimate = None
        if x is not None and y is not None and (op != "/" or y):
            estimate = fn(x, y)
    if estimate is not None and not math.isfinite(estimate):
        estimate = None
    return CellValue(bounded_ratio(exact), estimate)


class _Expression:
    """Reduce the bounded token stream without Python syntax or recursion."""

    def __init__(self):
        self.ops: list[str] = []
        self.operands: list[CellValue] = []
        self.need_value = True

    def reduce(self, level):
        while self.ops and _PRECEDENCE.get(self.ops[-1], 0) >= level:
            op = self.ops.pop()
            operand = self.operands.pop()
            if op in {"pos", "neg"}:
                self.operands.append(_unary(op, operand))
            else:
                self.operands.append(_combine(op, self.operands.pop(), operand))

    def accept_operator(self, kind, sub, value):
        if self.need_value:
            if kind == "OPERATOR-PREFIX" and value in {"-", "+"}:
                self.ops.append("neg" if value == "-" else "pos")
            elif (kind, sub, value) in {
                ("PAREN", "OPEN", "("),
                ("FUNC", "OPEN", "SQRT("),
                ("FUNC", "OPEN", "ABS("),
            }:
                self.ops.append(value)
            else:
                return False
        elif kind == "OPERATOR-INFIX" and value in {"+", "-", "*", "/", "^"}:
            self.reduce(_PRECEDENCE[value])
            self.ops.append(value)
            self.need_value = True
        elif kind == "OPERATOR-POSTFIX" and value == "%":
            self.reduce(4)
            self.operands[-1] = _unary("%", self.operands[-1])
        elif (kind, sub, value) in {("PAREN", "CLOSE", ")"), ("FUNC", "CLOSE", ")")}:
            self.reduce(1)
            if not self.ops:
                raise ValueError("unmatched closing bracket")
            opening = self.ops.pop()
            if (opening == "(") != (kind == "PAREN"):
                raise ValueError("mismatched function")
            if opening != "(":
                self.operands[-1] = _unary(opening, self.operands[-1])
        else:
            raise ValueError("missing worksheet operator")
        return True

    def push(self, amount):
        if not self.need_value:
            raise ValueError("unexpected worksheet operand")
        self.operands.append(amount)
        self.need_value = False

    def result(self):
        if self.need_value:
            raise ValueError("missing worksheet operand")
        self.reduce(1)
        if self.ops or len(self.operands) != 1:
            raise ValueError("unclosed formula")
        return self.operands[0]


class Sheet:
    """Bounded evaluation of one set of obligations in a single workbook."""

    def __init__(self, rows, title="", workbook=None):
        self.home = sheet_key(title)
        self.views = {self.home: rows}
        self.available = {}
        self.attempted = set()
        self.remaining = MAX_CELLS - sum(map(len, rows))
        if workbook is not None:
            for ws in workbook.worksheets:
                name = sheet_key(ws.title)
                if name in self.available:
                    raise ValueError("unsupported duplicate sheet names")
                self.available[name] = ws
        self.values: dict[Cell, CellValue] = {}
        self.stack: list[Cell] = []
        self.saved = SavedResults(workbook) if workbook is not None else None
        self.displays: dict[Cell, Fraction] = {}
        self.issues: dict[Cell, str] = {}
        self.rounded: set[Cell] = set()
        self.normalized: Sheet | None = None
        self.fuel = 2 * MAX_CELLS

    def reader_exact(self, at: Cell) -> Fraction:
        """Isolate lost input digits from cancellation in later float arithmetic.

        Repeat the exact calculation on the reader's decimal spellings only
        where binary64 alone would change a failure. Reuse already loaded
        data, with a separate bounded memo table and no further XML reads.
        """
        if self.normalized is None:
            self.normalized = Sheet([])
            self.normalized.views = self.views
        return self.normalized.value(at).exact

    def cell(self, at: Cell):
        name, row, col = at
        if name not in self.views:
            # Never read files outside the archive or repeat a failed load.
            if self.remaining <= 0 or name not in self.available or name in self.attempted:
                raise ValueError("unavailable worksheet or dependency budget")
            self.attempted.add(name)
            rows = sheet_rows(self.available[name])
            self.remaining -= sum(map(len, rows))
            if self.remaining < 0:
                raise ValueError("combined worksheet budget")
            self.views[name] = rows
        return self.views[name][row - 1][col - 1]

    def value(self, at: Cell) -> CellValue:
        amount = self._calculate_cell(at)
        # Carry a dependency warning to its caller even on a memoized read.
        # An unrelated formula in the same workbook remains independently testable.
        if self.stack and at in self.issues:
            self.issues.setdefault(self.stack[-1], self.issues[at])
        if self.stack and at in self.rounded:
            self.rounded.add(self.stack[-1])
        return amount

    def _calculate_cell(self, at: Cell) -> CellValue:
        self.fuel -= 1
        if self.fuel < 0 or len(self.stack) > 32:
            raise ValueError("dependency budget")
        if at in self.stack:
            raise Broken("circular cell reference")
        if at in self.values:
            return self.values[at]
        value = self.cell(at)
        if isinstance(value, Formula):
            self.stack.append(at)
            try:
                out = self.calculate(value, at[0])
            finally:
                self.stack.pop()
        elif type(value) in (float, int, Decimal):
            if self.saved is not None:
                exact = self.saved.literal(self.available[at[0]], at[1:], value)
                if exact != number(value):
                    self.rounded.add(at)
                value = exact
            out = CellValue.literal(value)
        else:
            # A range containing text such as "10" must not be credited with
            # a contribution of ten. Numeric obligations require numeric cells.
            raise Broken("missing, nonnumeric or error cell in required calculation")
        if self.saved is not None:
            ws = self.available[at[0]]
            if ws.sheet_state != "visible":
                self.issues[at] = "hidden target or supporting worksheet"
            elif isinstance(value, Formula):
                display, issue = self.saved.compare(ws, at[1:], out)
                if issue:
                    self.issues.setdefault(at, issue)
                if display is not None:
                    self.displays[at] = display
            if not self.saved.exposed(ws, at[1:]):
                self.issues.setdefault(at, "hidden or unresolved target or supporting cell")
        self.values[at] = out
        return out

    @staticmethod
    def rectangle(ref: Reference, current: str) -> tuple[str, int, int, int, int]:
        title, lo, hi = ref
        if hi is None:
            raise ValueError("expected a rectangular range")
        a, b = lo
        height, width = hi[0] - a + 1, hi[1] - b + 1
        if min(height, width) < 1 or height * width > MAX_CELLS:
            raise ValueError("unsupported range")
        return title or current, a, b, height, width

    def aggregate(
        self, op: str, left: Reference, current: str, right: Reference | None = None
    ) -> CellValue:
        """Inspect the complete numeric rectangle, including non-extreme entries.

        Require identical row and column counts for paired products. Never
        flatten mismatched shapes or silently skip a blank, error or text
        cell. Dependencies consume the same fuel as ordinary scalar cells.
        """
        name, row, col, height, width = self.rectangle(left, current)
        if op not in {"SUM", "MIN", "MAX", "AVERAGE", "SUMPRODUCT"}:
            raise ValueError("unsupported worksheet reduction")
        if (op == "SUMPRODUCT") != (right is not None):
            raise ValueError("expected two ranges for SUMPRODUCT only")
        if right is not None:
            other, top, start, h, w = self.rectangle(right, current)
            if (height, width) != (h, w):
                raise ValueError("paired ranges must have the same shape")
        count = height * width
        if count * (2 if right is not None else 1) > self.fuel:
            raise ValueError("dependency budget")
        extreme = {"MIN": min, "MAX": max}.get(op)
        exact = Fraction()
        approx = 0.0
        for r in range(height):
            for c in range(width):
                x = self.value((name, row + r, col + c))
                value, rounded = x.exact, x.floating
                if right is not None:
                    y = self.value((other, top + r, start + c))
                    value = bounded_ratio(value * y.exact)
                    rounded = None if rounded is None or y.floating is None else rounded * y.floating
                if rounded is not None and not math.isfinite(rounded):
                    rounded = None
                if extreme:
                    # Compare the two interpretations independently. An unknown
                    # floating operand cannot be discarded as non-governing.
                    exact = extreme(exact, value) if r or c else value
                    if approx is None or rounded is None:
                        approx = None
                    else:
                        approx = extreme(approx, rounded) if r or c else rounded
                else:
                    exact = bounded_ratio(exact + value, partial_sum=True)
                    approx = None if approx is None or rounded is None else approx + rounded
        if op == "AVERAGE":
            exact /= count
            approx = None if approx is None else approx / count
        return CellValue(bounded_ratio(exact), approx)

    def calculate(self, text: str, current: str) -> CellValue:
        """Only scalar arithmetic and complete, named range functions are supported."""
        parts = tokens(text)
        expr = _Expression()
        i = 0
        while i < len(parts):
            kind, sub, value = parts[i]
            i += 1
            if expr.accept_operator(kind, sub, value):
                continue
            if kind == "OPERAND" and sub == "RANGE" and value[2] is None:
                amount = self.value((value[0] or current, *value[1]))
            elif kind == "OPERAND" and sub == "NUMBER" and NUMERIC.fullmatch(value):
                amount = CellValue.literal(value)
            elif kind == "OPERAND" and sub == "ERROR":
                raise Broken("worksheet contains an error reference")
            elif (
                (kind, sub) == ("FUNC", "OPEN")
                and value in {"SUM(", "MIN(", "MAX(", "AVERAGE("}
                and i + 1 < len(parts)
                and parts[i][:2] == ("OPERAND", "RANGE")
                and parts[i + 1] == ("FUNC", "CLOSE", ")")
            ):
                amount = self.aggregate(value[:-1], parts[i][2], current)
                i += 2
            elif (
                (kind, sub, value) == ("FUNC", "OPEN", "SUMPRODUCT(")
                and i + 3 < len(parts)
                and parts[i][:2] == ("OPERAND", "RANGE")
                and parts[i + 1] == ("SEP", "ARG", ",")
                and parts[i + 2][:2] == ("OPERAND", "RANGE")
                and parts[i + 3] == ("FUNC", "CLOSE", ")")
            ):
                amount = self.aggregate("SUMPRODUCT", parts[i][2], current, parts[i + 2][2])
                i += 4
            else:
                raise ValueError("unsupported function or operand")
            expr.push(amount)
        return expr.result()


def check_formulas(
    path: str, rows: list[list], formulas: dict, *, title: str = "", workbook=None
) -> list[Check]:
    return inspect_sheet(path, Sheet(rows, title, workbook), formulas, title=title)


def inspect_sheet(path: str, sheet: Sheet, formulas: dict, *, title: str) -> list[Check]:
    """Reuse the same version's physical cell and visibility inspection."""
    if not isinstance(formulas, dict) or not 1 <= len(formulas) <= 128:
        raise ValueError("unsupported number of formula obligations")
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
            elif (
                not agrees
                and target in sheet.rounded
                and amount.floating is not None
                and math.isfinite(amount.floating)
                and within(Decimal(str(amount.floating)), expected_value, tolerance)
                and within(sheet.reader_exact(target), expected_value, tolerance)
            ):
                agrees = None
                meta["reason"] = "Workbook rounding would change the verdict on a stored operand."
            elif agrees and target in sheet.issues:
                agrees = None
                meta["reason"] = sheet.issues[target]
            elif (
                agrees
                and target in sheet.displays
                and not within(sheet.displays[target], expected_value, tolerance)
            ):
                agrees = None
                meta["reason"] = "The saved result falls outside the required tolerance."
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

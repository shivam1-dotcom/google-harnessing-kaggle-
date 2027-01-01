"""Project typed arithmetic onto a new, single-sheet Excel workbook.

Only links compiled here may become worksheet formulas. Opaque task data and
model-provided strings never enter the Excel expression language.
"""

from __future__ import annotations

import ast
import io
import math
import operator
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import PurePosixPath
from time import perf_counter
from xml.etree import ElementTree
from zipfile import ZipFile

from .cell_scope import needs_live_review
from .checks import State, compare, result
from .checks.formulas import Sheet, address, tokens
from .checks.sources import Formula, sheet_rows, spreadsheet, workbook
from .evidence import expression, number, unit, within

ARITHMETIC = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/"}
BINARY = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


@dataclass(frozen=True)
class Link:
    key: str
    formula: Formula


def requested(text):
    return needs_live_review(text)


def bind(spec, facts, calcs, token):
    """Bind references to exact input cells, never a rounded value or a pasted answer."""
    if "_links" in spec:
        raise ValueError("worksheet bindings are internal")
    if "members" in spec:
        for child in spec["members"]:
            bind(child, facts, calcs, token)
        return
    if PurePosixPath(spec["path"]).suffix.lower() != ".xlsx":
        return
    rows = spec.get("rows")
    if (
        not isinstance(rows, list)
        or len(rows) > 5000
        or any(not isinstance(r, list) or len(r) > 256 for r in rows)
        or sum(map(len, rows)) > 50000
    ):
        raise ValueError("expected bounded worksheet rows")
    if not any(isinstance(v, str) and ":formula}}" in v for row in rows for v in row):
        return
    from openpyxl.utils import get_column_letter

    positions = defaultdict(list)
    targets = {}
    for i, row in enumerate(rows, 1):
        for j, text in enumerate(row, 1):
            match = token.fullmatch(text) if isinstance(text, str) else None
            if not match or match[2] in {"unit", "revision"}:
                continue
            key, fmt = match.groups()
            location = get_column_letter(j) + str(i)
            positions[key].append((location, fmt))
            if fmt == "formula":
                if key not in calcs:
                    raise ValueError("a formula must refer to a calculated quantity")
                targets[location] = key
    if not 1 <= len(targets) <= 128:
        raise ValueError("use 1 to 128 complete worksheet formula cells")
    if any(len(positions[k]) != 1 for k in targets.values()):
        raise ValueError("use each live result in one cell")
    expanded = {}

    def scale_of(key):
        return unit(facts[key].unit)[0]

    def scaled(term, scale, sign):
        return term if scale == 1 else f"({term}{sign}{scale})"

    def method(key, depth=0):
        # Project.plan has already resolved the DAG. Bound nested expansion
        # before it can multiply the size of a reused, unprinted subexpression.
        if depth > 32:
            raise ValueError("too many nested worksheet calculations")
        if key not in expanded:
            source = calcs[key]["expression"]

            def visit(node):
                match node:
                    case ast.Name(id=name):
                        refs = positions.get(name)
                        if not refs and name in calcs:
                            return method(name, depth + 1)
                        if not refs or len(refs) != 1:
                            raise ValueError(
                                f"show one exact numeric input or linked result for {name}"
                            )
                        at, fmt = refs[0]
                        if name not in calcs and fmt and fmt.startswith("as("):
                            scale, dim, _ = unit(fmt[3:-1])
                            if dim != unit(facts[name].unit)[1]:
                                raise ValueError("worksheet input has an incompatible unit")
                            return scaled(at, scale, "*")
                        if fmt != ("formula" if name in calcs else None):
                            raise ValueError(
                                f"show one exact numeric input or linked result for {name}"
                            )
                        return scaled(at, scale_of(name), "*")
                    case ast.Constant(value=v) if type(v) in (int, float):
                        return str(
                            number(ast.get_source_segment(source, node) if isinstance(v, float) else v)
                        )
                    case ast.UnaryOp(operand=a, op=op):
                        term = "(" + ("-" if isinstance(op, ast.USub) else "+") + visit(a) + ")"
                    case ast.Call(func=ast.Name(id="sqrt"), args=[a], keywords=[]):
                        # The graph requires a rational root and even dimensions.
                        # Preserve the calculation in the sheet so an edit to
                        # one of the measured components updates the result.
                        term = "SQRT(" + visit(a) + ")"
                    case ast.BinOp(left=a, right=b, op=ast.Pow()):
                        if (
                            not isinstance(b, ast.Constant)
                            or type(b.value) is not int
                            or not 1 <= b.value <= 4
                        ):
                            raise ValueError("use positive literal powers up to four in worksheets")
                        term = "(" + "*".join([visit(a)] * b.value) + ")"
                    case ast.BinOp(left=a, right=b, op=op) if type(op) in ARITHMETIC:
                        term = f"({visit(a)}{ARITHMETIC[type(op)]}{visit(b)})"
                    case _:
                        raise ValueError("unsupported worksheet arithmetic")
                if len(term) > 511:
                    raise ValueError("use intermediate formula cells")
                return term

            expanded[key] = visit(expression(source)[0])
        return expanded[key]

    links = {}
    for at, key in targets.items():
        formula = Formula("=" + scaled(method(key), scale_of(key), "/"))
        tokens(formula)
        links[at] = Link(key, formula)
    spec["_links"] = links


def tolerance(amount):
    """A zero result has zero absolute allowance. Scale the rest exactly."""
    if not amount:
        return Decimal(0)
    _, digits, exponent = amount.as_tuple()
    return Decimal((0, digits, exponent - 12))


def obligations(spec, facts):
    return {
        cell: dict(
            expression=link.formula,
            value=facts[link.key].value,
            tolerance=tolerance(facts[link.key].value),
        )
        for cell, link in spec["_links"].items()
    }


def values(rows, required):
    """Recompute exactly and cross-check an independent binary64 evaluation."""
    sheet = Sheet(rows)
    calculated = {}

    def native(node):
        match node:
            case ast.Name(id=cell):
                if cell not in calculated:
                    row, col = address(cell)
                    v = rows[row - 1][col - 1]
                    # Only previously compiled formulas are interpreted here.
                    calculated[cell] = (
                        native(ast.parse(v[1:], mode="eval").body)
                        if isinstance(v, Formula)
                        else float(number(v))
                    )
                return calculated[cell]
            case ast.Constant(value=v) if type(v) in (int, float):
                return float(v)
            case ast.Call(func=ast.Name(id="SQRT"), args=[arg], keywords=[]):
                return math.sqrt(native(arg))
            case ast.UnaryOp(operand=a, op=op):
                return (-1 if isinstance(op, ast.USub) else 1) * native(a)
            case ast.BinOp(left=a, right=b, op=op) if type(op) in BINARY:
                return BINARY[type(op)](native(a), native(b))
            case _:
                raise ValueError("invalid generated arithmetic")

    cache = {}
    for cell, rule in required.items():
        # The saved formula reader detects cycles, blanks and excessive depth.
        # This second evaluation takes a separate route through the generated
        # formula text and never receives the reader's intermediate values.
        try:
            high = sheet.value((sheet.home, *address(cell)))
            approx = number(native(ast.Name(id=cell)))
        except (ArithmeticError, RecursionError) as exc:
            raise ValueError("unstable worksheet arithmetic") from exc
        if not high.agrees(rule["value"], rule["tolerance"]) or not within(
            approx, rule["value"], rule["tolerance"]
        ):
            raise ValueError("worksheet precision insufficient for this result")
        cache[cell] = str(approx)
    return cache


def cache_new(raw: bytes, required: dict) -> bytes:
    """Insert checked numeric caches only in our own newly serialized worksheet."""
    # Use the numeric values actually serialized, including any rounding by
    # the writer. Re-check the resulting file separately after the transaction.
    cells = values(spreadsheet(raw)[1], required)
    dest = io.BytesIO()
    with ZipFile(io.BytesIO(raw)) as original, ZipFile(dest, "w") as updated:
        found = set()
        for member in original.infolist():
            content = original.read(member)
            if member.filename == "xl/worksheets/sheet1.xml":
                root = ElementTree.fromstring(content)
                for cell in root.findall(".//{*}c"):
                    ref = cell.get("r")
                    if ref in cells:
                        slot = cell.find("{*}v")
                        if slot is None or cell.find("{*}f") is None or ref in found:
                            raise ValueError("worksheet formula cell missing or repeated")
                        found.add(ref)
                        slot.text = cells[ref]
                content = ElementTree.tostring(root, encoding="utf-8")
            updated.writestr(member, content)
    if found != cells.keys():
        raise ValueError("unwritten worksheet formula")
    return dest.getvalue()


def check_cache(spec, raw, expected, required):
    """Verify the values that readers without a recalculation engine will actually see."""
    path = spec["path"]
    key = "file/" + path + "/cached"
    detail = dict(outputs=(path,), start=perf_counter())
    wanted = "one visible sheet with typed inputs and current numeric caches"
    try:
        from openpyxl.utils import get_column_letter

        title = spec.get("sheet", "Schedule")
        with workbook(raw, data_only=True) as wb:
            if (
                wb.sheetnames != [title]
                or wb[title].sheet_state != "visible"
                or not wb.calculation
                or wb.calculation.calcMode != "auto"
                or not wb.calculation.fullCalcOnLoad
            ):
                return result(key, State.FAIL, wb.sheetnames, wanted, **detail)
            actual = sheet_rows(wb[title])
        errors = []
        for i, (observed, row) in enumerate(zip(actual, expected, strict=True), 1):
            for j, (value, target) in enumerate(zip(observed, row, strict=True), 1):
                at = get_column_letter(j) + str(i)
                if at in required or type(target) in (int, float):
                    amount = required[at]["value"] if at in required else number(target)
                    ok = type(value) in (int, float) and within(
                        number(value), amount, tolerance(amount)
                    )
                else:
                    ok = value == target or (value is None and target == "")
                if not ok:
                    errors.append(at)
        return compare(key, not errors, errors[:30], wanted, **detail)
    except Exception as exc:
        return result(key, State.UNKNOWN, type(exc).__name__, wanted, **detail)

"""Reconcile physical rows and columns with read-only spreadsheet values.

openpyxl's streaming reader omits dimension visibility. Parse only the sheet
named by the workbook relationship. Never remove hidden matches and then
pretend the remaining issue is the only one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO
from math import isfinite
from zipfile import ZipFile

from defusedxml.ElementTree import iterparse

from ..evidence import number

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


@dataclass(frozen=True, slots=True)
class StoredNumber:
    """A literal whose original digits do not survive the streaming reader."""

    position: tuple[int, int]
    exact: Decimal
    rounded: Decimal

    def __str__(self):
        return str(self.exact)


def literal_number(cell) -> Decimal:
    """Require one bounded numeric token from the original worksheet XML."""
    if cell.get("t", "n") != "n" or len(cell) != 1 or cell[0].tag != NS + "v" or len(cell[0]):
        raise ValueError("ambiguous numeric cell")
    token = (cell[0].text or "").strip()
    if len(token) > 128 or not DECIMAL.fullmatch(token):
        raise ValueError("invalid worksheet number")
    return number(token)


class AmbiguousCell(ValueError):
    """The saved package does not uniquely locate a worksheet cell."""


class ConcealedSheet(ValueError):
    """The package itself rules out every reading from this sheet."""


def _physical_number(cell, rows, seen, *, reconcile):
    """Reconcile a numeric cell with the original text before a boundary comparison."""
    from openpyxl.utils.cell import coordinate_to_tuple

    ref = cell.get("r", "")
    if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", ref) or ref in seen:
        raise AmbiguousCell("missing or repeated worksheet address")
    seen.add(ref)
    i, j = coordinate_to_tuple(ref)
    if i > len(rows) or j > len(rows[i - 1]):
        raise ValueError("disagreement on worksheet extent")
    previous = rows[i - 1][j - 1]
    if type(previous) not in (float, int):
        return
    # The quantitative-condition reader also requires unformatted numbers.
    # A style may rescale or conceal the controlling printed quantity.
    if not reconcile and cell.get("s", "0") != "0":
        rows[i - 1][j - 1] = None
        return
    scalar = literal_number(cell)
    if (float(scalar) if type(previous) is float else scalar) != previous:
        raise ValueError("inconsistent worksheet number")
    if not reconcile:
        rows[i - 1][j - 1] = scalar
    elif scalar != (rounded := number(previous)):
        rows[i - 1][j - 1] = StoredNumber((i, j), scalar, rounded)


def literal_cells_only(book) -> bool:
    """Check actual cell elements on every referenced sheet, including hidden ones.

    The caller supplies a read-only workbook after the package-size guard.
    Neither cached numeric values nor the declared used range prove absence
    of formulas. A typed string beginning with '=' is still literal text.
    """
    from .sources import MAX_CELLS

    sheets = tuple(ws._worksheet_path for ws in book.worksheets)
    if not sheets or len(set(sheets)) != len(sheets) or len(sheets) != len(book.sheetnames):
        raise ValueError("unsupported or ambiguous worksheet relationships")
    remaining = MAX_CELLS
    for path in sheets:
        data = 0
        with book._archive.open(path) as stream:
            for _, element in iterparse(stream, events=("end",), forbid_dtd=True):
                kind = element.tag.rsplit("}", 1)[-1]
                if kind == "f":
                    return False
                if kind == "c":
                    remaining -= 1
                    if remaining < 0:
                        raise ValueError("literal cell audit exceeds workbook limit")
                if kind == "sheetData":
                    data += 1
                element.clear()
        if kind != "worksheet" or data != 1:
            raise ValueError("incomplete worksheet cell data")
    return True


def _zero(value):
    if value is None:
        return False
    extent = float(value)
    return not isfinite(extent) or extent <= 0


@dataclass(frozen=True)
class SheetVisibility:
    hidden_rows: frozenset[int]
    hidden_columns: bytes
    worksheets: tuple[str, ...] = ()

    def exposed(self, row: int, column: int) -> bool:
        return (
            1 <= row <= 1048576
            and 1 <= column <= 16384
            and row not in self.hidden_rows
            and (not self.hidden_columns or not self.hidden_columns[column])
        )

    def require(self, rows, columns):
        if any(i in self.hidden_rows for i in rows) or (
            self.hidden_columns and any(not 1 <= i <= 16384 or self.hidden_columns[i] for i in columns)
        ):
            raise ValueError("measurement or supporting evidence is concealed on the worksheet")

    @classmethod
    def read(
        cls, raw: bytes, sheet_path: str, *, worksheets=(), measurement_rows=None, reconcile=False
    ):
        """One bounded pass per selected worksheet version, after package checks."""
        visibility = VisibilityScan()
        seen = set()
        with ZipFile(BytesIO(raw)) as archive, archive.open(sheet_path) as stream:
            for _, item in iterparse(stream, events=("end",), forbid_dtd=True):
                tag = item.tag.rsplit("}", 1)[-1]
                if measurement_rows is not None:
                    if tag == "v":
                        # Retain the original lexeme until its enclosing cell ends.
                        continue
                    if tag == "c":
                        _physical_number(item, measurement_rows, seen, reconcile=reconcile)
                if tag in {"sheetFormatPr", "row", "col"}:
                    visibility.observe(item)
                item.clear()
        return visibility.finish(worksheets)


class VisibilityScan:
    """Share a worksheet's streaming pass with literal and formula evidence."""

    def __init__(self):
        self.hidden_rows = set()
        self.boundaries = {}
        self.row = 0

    def observe(self, item):
        tag = item.tag.rsplit("}", 1)[-1]
        if tag == "sheetFormatPr":
            if (
                item.get("zeroHeight", "0") not in {"0", "false"}
                or _zero(item.get("defaultRowHeight"))
                or _zero(item.get("defaultColWidth"))
            ):
                raise ConcealedSheet("worksheet defaults conceal cells")
        elif tag == "row":
            row = int(item.get("r", self.row + 1))
            if row <= self.row or row > 1048576:
                raise ValueError("ambiguous worksheet row position")
            self.row = row
            if item.get("hidden", "0") not in {"0", "false"} or _zero(item.get("ht")):
                self.hidden_rows.add(row)
        elif tag == "col" and (
            item.get("hidden", "0") not in {"0", "false"} or _zero(item.get("width"))
        ):
            first = int(item.get("min", "0"))
            end = int(item.get("max", "0")) + 1
            if not 1 <= first < end <= 16385:
                raise ValueError("invalid hidden column range")
            self.boundaries[first] = self.boundaries.get(first, 0) + 1
            self.boundaries[end] = self.boundaries.get(end, 0) - 1

    def finish(self, worksheets=()) -> SheetVisibility:
        # A difference array bounds large overlapping column groups.
        mask = b""
        if self.boundaries:
            hidden = bytearray(16385)
            total = 0
            for i in range(1, len(hidden)):
                total += self.boundaries.get(i, 0)
                hidden[i] = total > 0
            mask = bytes(hidden)
        return SheetVisibility(frozenset(self.hidden_rows), mask, tuple(worksheets))


@dataclass(frozen=True)
class TablePosition:
    """One-based OOXML coordinates of a possibly sparse register."""

    sheet: SheetVisibility
    heading: int
    first_record: int
    columns: tuple[int, ...]

    def check(self, position, record, material):
        # Alignment can rename identity labels, but must not reorder columns.
        needed = [j for (key, j) in zip(record, self.columns, strict=True) if material(key)]
        self.sheet.require((self.heading, self.first_record + position), needed)

"""Reconcile physical rows and columns with read-only spreadsheet values.

openpyxl's streaming reader omits dimension visibility. Parse only the sheet
named by the workbook relationship. Never remove hidden matches and then
pretend the remaining issue is the only one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from io import BytesIO
from math import isfinite
from zipfile import ZipFile

from defusedxml.ElementTree import iterparse


class ConcealedSheet(ValueError):
    """The package itself rules out every reading from this sheet."""


def _physical_number(cell, rows, seen):
    """Reconcile a numeric cell with the original text before a boundary comparison."""
    from openpyxl.utils.cell import coordinate_to_tuple

    ref = cell.get("r", "")
    if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", ref) or ref in seen:
        raise ValueError("missing or repeated worksheet address")
    seen.add(ref)
    i, j = coordinate_to_tuple(ref)
    if i > len(rows) or j > len(rows[i - 1]):
        raise ValueError("disagreement on worksheet extent")
    previous = rows[i - 1][j - 1]
    if type(previous) not in (float, int):
        return
    values = [child.text for child in cell if child.tag.rsplit("}", 1)[-1] == "v"]
    if (
        cell.get("t", "n") != "n"
        or len(values) != 1
        or any(child.tag.rsplit("}", 1)[-1] == "f" for child in cell)
    ):
        raise ValueError("ambiguous numeric cell")
    # Non-default formats can hide a value, rescale it or display a date.
    if cell.get("s", "0") != "0":
        rows[i - 1][j - 1] = None
        return
    token = values[0] or ""
    if len(token) > 96 or "_" in token:
        raise ValueError("unsupported numeric cell")
    try:
        scalar = Decimal(token)
    except InvalidOperation as exc:
        raise ValueError("invalid worksheet number") from exc
    if (
        not scalar.is_finite()
        or abs(scalar.adjusted()) > 90
        or (float(scalar) if type(previous) is float else scalar) != previous
    ):
        raise ValueError("inconsistent worksheet number")
    rows[i - 1][j - 1] = scalar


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

    def require(self, rows, columns):
        if any(i in self.hidden_rows for i in rows) or (
            self.hidden_columns and any(not 1 <= i <= 16384 or self.hidden_columns[i] for i in columns)
        ):
            raise ValueError("measurement or supporting evidence is concealed on the worksheet")

    @classmethod
    def read(cls, raw: bytes, sheet_path: str, *, worksheets=(), measurement_rows=None):
        """One bounded pass per selected worksheet version, after package checks."""
        hidden_rows = set()
        # Excel permits columns 1 through 16384. Use a difference array to
        # handle large overlapping ranges without expanding each one.
        boundaries = {}
        seen = set()
        number = 0
        with ZipFile(BytesIO(raw)) as archive, archive.open(sheet_path) as stream:
            for _, item in iterparse(stream, events=("end",), forbid_dtd=True):
                tag = item.tag.rsplit("}", 1)[-1]
                if measurement_rows is not None:
                    if tag == "v":
                        # Retain the original lexeme until its enclosing cell ends.
                        continue
                    if tag == "c":
                        _physical_number(item, measurement_rows, seen)
                if tag == "sheetFormatPr":
                    if (
                        item.get("zeroHeight", "0") not in {"0", "false"}
                        or _zero(item.get("defaultRowHeight"))
                        or _zero(item.get("defaultColWidth"))
                    ):
                        raise ConcealedSheet("worksheet defaults conceal cells")
                elif tag == "row":
                    row = int(item.get("r", number + 1))
                    if row <= number or row > 1048576:
                        raise ValueError("ambiguous worksheet row position")
                    number = row
                    if item.get("hidden", "0") not in {"0", "false"} or _zero(item.get("ht")):
                        hidden_rows.add(row)
                elif tag == "col" and (
                    item.get("hidden", "0") not in {"0", "false"} or _zero(item.get("width"))
                ):
                    first = int(item.get("min", "0"))
                    end = int(item.get("max", "0")) + 1
                    if not 1 <= first < end <= 16385:
                        raise ValueError("invalid hidden column range")
                    boundaries[first] = boundaries.get(first, 0) + 1
                    boundaries[end] = boundaries.get(end, 0) - 1
                item.clear()
        mask = b""
        if boundaries:
            hidden = bytearray(16385)
            total = 0
            for i in range(1, len(hidden)):
                total += boundaries.get(i, 0)
                hidden[i] = total > 0
            mask = bytes(hidden)
        return cls(frozenset(hidden_rows), mask, tuple(worksheets))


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

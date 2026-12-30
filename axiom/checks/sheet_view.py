"""Reconcile physical rows and columns with read-only spreadsheet values.

openpyxl's streaming reader omits dimension visibility. Parse only the sheet
named by the workbook relationship. Never remove hidden matches and then
pretend the remaining issue is the only one.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from math import isfinite
from zipfile import ZipFile

from defusedxml.ElementTree import iterparse


class ConcealedSheet(ValueError):
    """The package itself rules out every reading from this sheet."""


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
    def read(cls, raw: bytes, sheet_path: str, *, worksheets=()):
        """One bounded pass per selected worksheet version, after package checks."""
        hidden_rows = set()
        # Excel permits columns 1 through 16384. Use a difference array to
        # handle large overlapping ranges without expanding each one.
        boundaries = {}
        number = 0
        with ZipFile(BytesIO(raw)) as archive, archive.open(sheet_path) as stream:
            for _, item in iterparse(stream, events=("end",), forbid_dtd=True):
                tag = item.tag.rsplit("}", 1)[-1]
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

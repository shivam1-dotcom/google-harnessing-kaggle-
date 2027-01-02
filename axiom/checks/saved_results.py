"""Read stored formula answers without using them as calculation inputs."""

from __future__ import annotations

import re
from decimal import Decimal
from fractions import Fraction

from defusedxml.ElementTree import iterparse

from ..evidence import number
from .sheet_view import DECIMAL, NS, VisibilityScan, literal_number
from .sources import MAX_CELLS

ORDINARY = object()
RELATIVE = Fraction(1, 10**12)
INVALID = object()


def _stored(cell):
    values = cell.findall(NS + "v")
    formulas = cell.findall(NS + "f")
    if (
        len(formulas) != 1
        or len(values) > 1
        or cell.get("t", "n") != "n"
        or any(child.tag not in (NS + "f", NS + "v") for child in cell)
        or (values and len(values[0]))
    ):
        return INVALID
    if not values or values[0].text is None:
        return None  # Freshly written workbooks commonly omit stored results.
    token = values[0].text.strip()
    if len(token) > 128 or not DECIMAL.fullmatch(token):
        return INVALID
    try:
        return Fraction(number(token))
    except ValueError:
        return INVALID


class SavedResults:
    """Bound the physical cell count across only the worksheets we visit.

    The streaming reader normally returns either the formula or its cached
    value, and can round stored decimals. Reopen the original XML member of
    the same guarded package so duplicates and exact cache tokens survive.
    """

    def __init__(self, book):
        self.archive = book._archive
        self.pages = {}
        self.visibility = {}
        self.remaining = MAX_CELLS
        paths = [ws._worksheet_path for ws in book.worksheets]
        self.unique = len(paths) == len(set(paths))

    def _read(self, path):
        from openpyxl.utils.cell import coordinate_to_tuple

        results = {}
        visibility = VisibilityScan()
        data = 0
        with self.archive.open(path) as stream:
            for _, element in iterparse(stream, events=("end",), forbid_dtd=True):
                if element.tag == NS + "c":
                    self.remaining -= 1
                    ref = element.get("r", "")
                    if self.remaining < 0 or not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", ref):
                        return None
                    position = coordinate_to_tuple(ref)
                    if position in results:
                        results[position] = INVALID
                    elif element.find(NS + "f") is not None:
                        results[position] = _stored(element)
                    elif element.get("t", "n") == "n":
                        # Keep extra digits only where the public float spelling
                        # loses them. Distinguish ordinary numbers from empty
                        # formula caches and invalidate duplicate addresses.
                        try:
                            scalar = literal_number(element)
                            results[position] = (
                                scalar if scalar != Decimal(str(float(scalar))) else ORDINARY
                            )
                        except ValueError:
                            results[position] = INVALID
                    else:
                        results[position] = INVALID
                    element.clear()
                elif element.tag in (NS + "row", NS + "col", NS + "sheetFormatPr"):
                    if visibility is not None:
                        try:
                            visibility.observe(element)
                        except (ValueError, OverflowError):
                            # An uncertain layout cannot support approval.
                            # Keep the numbers for any provable discrepancy.
                            visibility = None
                    element.clear()
                elif element.tag == NS + "sheetData":
                    data += 1
                    element.clear()
        if data != 1 or element.tag != NS + "worksheet":
            return None
        if visibility is not None:
            self.visibility[path] = visibility.finish()
        return results

    def exposed(self, ws, position):
        # Called after checking this operand or formula in the same page.
        layout = self.visibility.get(ws._worksheet_path)
        return layout is not None and layout.exposed(*position)

    def _entry(self, ws, position):
        path = ws._worksheet_path
        if not self.unique:
            return INVALID
        if path not in self.pages:
            # Never retry a failed load once per dependent cell.
            self.pages[path] = None
            self.pages[path] = self._read(path)
        page = self.pages[path]
        return page.get(position, INVALID) if page is not None else INVALID

    def literal(self, ws, position, previous):
        entry = self._entry(ws, position)
        if entry is ORDINARY:
            return previous
        if (
            not isinstance(entry, Decimal)
            or (float(entry) if type(previous) is float else entry) != previous
        ):
            raise ValueError("ambiguous worksheet operand")
        return entry

    def compare(self, ws, position, amount):
        if not self.unique:
            return None, "ambiguous worksheet relationship"
        shown = self._entry(ws, position)
        if shown is not None and not isinstance(shown, Fraction):
            return None, "ambiguous, erroneous or nonnumeric worksheet cache"
        # This screen supplements the caller's actual decision tolerance.
        limit = abs(amount.exact) * RELATIVE
        if shown is not None and abs(shown - amount.exact) > limit:
            return None, "saved formula cache conflicts with recalculation"
        if amount.floating is None or abs(Fraction(number(amount.floating)) - amount.exact) > limit:
            return None, "worksheet arithmetic is numerically unstable"
        return shown, ""

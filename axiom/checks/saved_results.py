"""Read stored formula answers without using them as calculation inputs."""

from __future__ import annotations

import re
from fractions import Fraction

from defusedxml.ElementTree import iterparse

from ..evidence import number
from .sources import MAX_CELLS

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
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
        self.remaining = MAX_CELLS
        paths = [ws._worksheet_path for ws in book.worksheets]
        self.unique = len(paths) == len(set(paths))

    def _read(self, path):
        from openpyxl.utils.cell import coordinate_to_tuple

        results = {}
        seen = set()
        data = 0
        with self.archive.open(path) as stream:
            for _, element in iterparse(stream, events=("end",), forbid_dtd=True):
                if element.tag == NS + "c":
                    self.remaining -= 1
                    ref = element.get("r", "")
                    if self.remaining < 0 or not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", ref):
                        return None
                    position = coordinate_to_tuple(ref)
                    if position in seen:
                        results[position] = INVALID
                    elif element.find(NS + "f") is not None:
                        results[position] = _stored(element)
                    seen.add(position)
                    element.clear()
                elif element.tag == NS + "row":
                    element.clear()
                elif element.tag == NS + "sheetData":
                    data += 1
                    element.clear()
        return results if data == 1 and element.tag == NS + "worksheet" else None

    def compare(self, ws, position, amount):
        path = ws._worksheet_path
        if not self.unique:
            return None, "ambiguous worksheet relationship"
        if path not in self.pages:
            # Never retry a failed load once per dependent formula.
            self.pages[path] = None
            self.pages[path] = self._read(path)
        page = self.pages[path]
        shown = page.get(position, INVALID) if page is not None else INVALID
        if shown is INVALID:
            return None, "ambiguous, erroneous or nonnumeric worksheet cache"
        # This screen supplements the caller's actual decision tolerance.
        limit = abs(amount.exact) * RELATIVE
        if shown is not None and abs(shown - amount.exact) > limit:
            return None, "saved formula cache conflicts with recalculation"
        if amount.floating is None or abs(Fraction(number(amount.floating)) - amount.exact) > limit:
            return None, "worksheet arithmetic is numerically unstable"
        return shown, ""

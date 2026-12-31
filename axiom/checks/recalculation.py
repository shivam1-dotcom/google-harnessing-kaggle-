"""Reopen internally linked numeric results on a saved sheet with no external evaluator."""

from __future__ import annotations

from fractions import Fraction
from hashlib import sha256

from ..evidence import number
from .formulas import Sheet
from .sheet_view import AmbiguousCell, StoredNumber
from .sources import Computed, Formula, read_primary, sheet_rows, workbook


class RecalculationError(ValueError):
    """A known impediment to reliable interpretation of the saved numbers."""


def _verified(raw: bytes, title: str, requested: dict) -> dict[tuple[int, int], Computed]:
    from openpyxl.utils.cell import get_column_letter

    with workbook(raw) as source:
        ws = source[title] if title else source.worksheets[0]
        if ws.sheet_state != "visible":
            raise RecalculationError("hidden target worksheet")
        engine = Sheet(sheet_rows(ws), ws.title, source)
        results = {}
        for (row, col), formula in requested.items():
            address = (engine.home, row, col)
            actual = engine.cell(address)
            if not isinstance(actual, Formula) or formula != actual:
                raise RecalculationError("saved formula moved")
            amount = engine.value(address)
            if address in engine.issues:
                raise RecalculationError(engine.issues[address])
            if amount.floating is None:
                raise RecalculationError("unresolved floating calculation")
            ref = f"{ws.title}!{get_column_letter(col)}{row}"
            results[row, col] = Computed(
                amount.exact, Fraction(number(amount.floating)), engine.displays.get(address), ref
            )
        return results


def recalculate(raw: bytes, title: str, formulas, cache=None) -> dict[tuple[int, int], Computed]:
    requested = {cell.position: cell for cell in formulas}
    if not requested:
        return {}
    # Cache only checked results, scoped to this read set, sheet and complete
    # file digest. No open workbooks or external references survive the call.
    if cache is None:
        return _verified(raw, title, requested)
    key = ("recalculated", sha256(raw).digest(), title)
    known = cache.get(key, {})
    missing = {k: v for k, v in requested.items() if k not in known}
    if missing:
        entries = _verified(raw, title, missing)
        if len(cache) < 8 and len(known) + len(entries) <= 4096:
            known.update(entries)
            cache[key] = known
        else:
            known = {**known, **entries}
    return {k: known[k] for k in requested}


def saved_reading(raw, location, *, cache):
    """Allow formulas only on the output side of an independent claim."""

    def calculate(cell):
        if isinstance(cell, StoredNumber):
            return Computed.literal(cell, location["sheet"])
        return recalculate(raw, location["sheet"], [cell], cache)[cell.position]

    try:
        return read_primary(raw, location, cache=cache, saved_cell=calculate)
    except AmbiguousCell as exc:
        raise RecalculationError(str(exc)) from exc

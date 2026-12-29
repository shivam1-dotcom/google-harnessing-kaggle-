"""Reopen internally linked numeric results on a saved sheet with no external evaluator."""

from __future__ import annotations

from fractions import Fraction
from hashlib import sha256

from ..evidence import number
from .formulas import Sheet, sheet_key
from .sources import Computed, Formula, read_primary, sheet_rows, workbook


class RecalculationError(ValueError):
    """A known impediment to reliable interpretation of the saved numbers."""


# Stability screen only. Physical constraints are tested again on each
# interpretation with their original limits, even inside this narrow band.
RELATIVE = Fraction(1, 10**12)


def _verified(raw: bytes, title: str, requested: dict) -> dict[tuple[int, int], Computed]:
    from openpyxl.utils.cell import get_column_letter

    with workbook(raw) as source:
        ws = source[title] if title else source.worksheets[0]
        if ws.sheet_state != "visible":
            raise RecalculationError("hidden target worksheet")
        engine = Sheet(sheet_rows(ws), ws.title, source)
        for position, formula in requested.items():
            address = (engine.home, *position)
            actual = engine.cell(address)
            if not isinstance(actual, Formula) or formula != actual:
                raise RecalculationError("saved formula moved")
            engine.value(address)
        # The same workbook bytes supply a second (cached) view. Its answers
        # never enter a calculation. A missing cache is normal for a newly
        # saved workbook. A populated cache must agree at every used formula.
        used = {}
        for at, amount in engine.values.items():
            if isinstance(engine.cell(at), Formula):
                used.setdefault(at[0], []).append((at, amount))
    with workbook(raw, data_only=True) as stored:
        available = {sheet_key(sheet.title): sheet for sheet in stored.worksheets}
        results = {}
        for name, group in used.items():
            ws = available[name]
            if ws.sheet_state != "visible":
                raise RecalculationError("a supporting formula is on a hidden worksheet")
            view = sheet_rows(ws)
            for (_, r, c), amount in group:
                exact = amount.exact
                limit = abs(exact) * RELATIVE
                if amount.floating is None:
                    raise RecalculationError("unresolved floating calculation")
                binary = Fraction(number(amount.floating))
                if abs(binary - exact) > limit:
                    raise RecalculationError("worksheet arithmetic is numerically unstable")
                shown = view[r - 1][c - 1]
                display = None
                if shown is not None:
                    if type(shown) not in (float, int):
                        raise RecalculationError("error or nonnumeric worksheet cache")
                    display = Fraction(number(shown))
                    if abs(display - exact) > limit:
                        raise RecalculationError("saved formula cache conflicts with recalculation")
                if name == engine.home and (r, c) in requested:
                    ref = f"{ws.title}!{get_column_letter(c)}{r}"
                    results[r, c] = Computed(exact, binary, display, ref)
        if any(available[k].sheet_state != "visible" for k in engine.views):
            raise RecalculationError("hidden supporting worksheet")
        if len(results) != len(requested):
            raise RecalculationError("incomplete calculation")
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
        return recalculate(raw, location["sheet"], [cell], cache)[cell.position]

    return read_primary(raw, location, cache=cache, saved_cell=calculate)

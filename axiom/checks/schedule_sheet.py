"""Cross-check cell addresses, quantities and recalculation for a reviewed schedule."""

from __future__ import annotations

from fractions import Fraction

from .. import render, worksheet
from ..evidence import Calculation, evaluate_exact, exact_convert, number
from .formulas import Sheet, tokens
from .sources import Formula


def _references(formula):
    found = set()
    for kind, sub, value in tokens(formula):
        if (kind, sub) == ("OPERAND", "RANGE"):
            title, position, last = value
            if title or last is not None:
                raise ValueError("an editable row requires direct references on the same sheet")
            found.add(position)
    return found


def inspected_rows(schedule, project):
    """Preview only a new worksheet with all inputs and all results in each row.

    A correct cached total can hide a reference to a different asset with
    equal measurements. Check the row identities and actual cell references.
    Then exercise the translated workbook on separate values that never enter
    the graph, preview, task files or evidence.
    """
    from openpyxl.utils import get_column_letter

    books = [spec for name, spec in project.specs.items() if name.lower().endswith(".xlsx")]
    if len(books) != 1 or not schedule.columns:
        raise ValueError("one editable worksheet required")
    spec = books[0]
    links = spec["_links"]
    rows = render.material(spec, project.facts)
    headers = schedule.columns.headers
    if (
        spec.get("sheet") != schedule.forms[0].layout.sheet
        or tuple(rows[0]) != headers
        or len(rows) != 1 + len(schedule.forms)
    ):
        raise ValueError("reviewed worksheet layout changed")

    seen = set()
    outputs = {}
    variables = {}
    for i, record in enumerate(schedule.forms):
        r = i + 2
        line = rows[r - 1]
        if len(line) != len(headers) or line[0] != record.layout.record:
            raise ValueError("worksheet record order changed")
        positions = {}
        targets = {}
        for col, (alias, label) in enumerate(schedule.columns.entries, 2):
            cell = get_column_letter(col) + str(r)
            value = line[col - 1]
            if label:
                key = record.symbols[alias]
                q = project.facts[key]
                if (
                    cell in links
                    or type(value) not in (int, float)
                    or Fraction(number(value)) != exact_convert(q.magnitude, q.unit, label)
                ):
                    raise ValueError("converted input is not exact")
                variables[key] = (r, col, label)
            else:
                key = f"row{i}_{alias}"
                link = links[cell]
                if (
                    link.key != key
                    or not isinstance(value, Formula)
                    or value != link.formula
                    or cell in seen
                ):
                    raise ValueError("unmatched live result")
                targets[key] = value
                outputs[key] = (r, col)
                seen.add(cell)
            if key in positions:
                raise ValueError("repeated worksheet input or result")
            positions[key] = (r, col)
        for key, formula in targets.items():
            calculation = project.graph.nodes["calc/" + key]
            if not isinstance(calculation, Calculation) or calculation.outputs != (key,):
                raise ValueError("missing row calculation")
            required = {positions[k] for k in calculation.inputs}
            if not required or _references(formula) != required:
                raise ValueError("worksheet references differ from the approved dependencies")
    if (
        seen != links.keys()
        or variables.keys() != project.readings.keys()
        or outputs.keys() != project.calcs.keys()
    ):
        raise ValueError("incomplete live schedule")

    # Check both interpreters on the original measurements. The writer and
    # independent reader will check serialized cells and caches again.
    worksheet.values(rows, worksheet.obligations(spec, project.facts))
    original = Sheet(rows)
    for key, at in outputs.items():
        if original.value(("", *at)).exact != project.facts[key].magnitude:
            raise ValueError("worksheet and engineering calculation disagree")

    # Use distinct synthetic integers in each column and row. A second
    # substitution reverses the order. Neither requires a sheet application.
    for reverse in (False, True):
        grid = [list(line) for line in rows]
        facts = {}
        for key, (r, c, label) in variables.items():
            amount = r * len(headers) + c
            if reverse:
                amount = (len(rows) - r + 1) * len(headers) + len(headers) - c + 1
            grid[r - 1][c - 1] = amount
            q = project.facts[key]
            facts[key] = q.with_exact(exact_convert(Fraction(amount), label, q.unit))
        trial = Sheet(grid)
        for key, calc in project.calcs.items():
            q = project.facts[key]
            expected = evaluate_exact(calc["expression"], facts, q.unit)
            if trial.value(("", *outputs[key])).exact != expected:
                raise ValueError("worksheet failed the independent recalculation")
            facts[key] = q.with_exact(expected)
    return rows[1:]

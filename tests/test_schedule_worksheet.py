"""Equal numbers must not hide a weak formula preview."""

import json
from dataclasses import replace
from io import BytesIO
from itertools import permutations

import pytest
from openpyxl import load_workbook

from axiom import worksheet
from axiom.checks.sources import Formula
from tests.test_live_schedules import DEST, EXCEL, PROMPT
from tests.test_schedules import CORRECT, TEXT, build, sources


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", list("CDE"))
@pytest.mark.parametrize("order", list(permutations(EXCEL.split(",")[1:])))
async def test_display_and_written_formula_agree_for_every_column_order(order, policy):
    columns = ("Asset ID", *order)
    p, m, f = await build(PROMPT.replace(EXCEL, ",".join(columns)))
    p.policy = policy
    offer = f.proposal(p.io, p.budget, policy)
    assert offer is not None
    preview = json.loads(offer.preview)
    assert preview["worksheet_headers"] == list(columns)
    shown = preview["worksheet_rows"]
    assert [row[0] for row in shown] == ["Y4", "004", "Y40"]
    assert not p.facts and not p.saved and not m.promoted
    request = offer.restore(f)
    assert request == CORRECT
    p.plan(**f.compile(request))
    await p.first_save(dependencies=f.versions)
    w = load_workbook(BytesIO(p.saved[DEST]), read_only=True)
    try:
        assert [list(row) for row in w.active.values] == [list(columns), *shown]
    finally:
        w.close()
    for row, (amps, volts) in zip(shown, [(60, 20000), (300, 12000), (600, 5000)], strict=True):
        assert row[columns.index("Current (mA)")] == amps
        assert row[columns.index("Voltage [mV]")] == volts
        assert row[columns.index("Power (W)")].startswith("=")
    assert all(m.files[k] == v for k, v in sources().items())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        "borrow",
        "extra",
        "constant",
        "same operands",
        "scale",
        "hidden",
        "position",
        "name",
        "input",
        "row",
        "literal",
        "empty",
        "label",
    ],
)
async def test_invalid_or_coincidentally_correct_methods_are_withheld(kind, monkeypatch):
    p, m, f = await build(PROMPT)
    original = worksheet.bind
    changed = []

    def wrong(spec, *args):
        original(spec, *args)
        if spec["path"] != DEST:
            return
        changed.append(spec["path"])
        link = spec["_links"]["C2"]
        expr = link.formula
        if kind == "borrow":
            # The next row's current is exactly five times the first.
            expr = expr.replace("B2", "(B3/5)")
        elif kind == "extra":
            expr += " + 0*B3"
        elif kind == "constant":
            expr = "=1.2"
        elif kind == "same operands":
            expr += "+(B2-60)"
        elif kind == "scale":
            expr = "=B2*D2/100000"
        elif kind == "hidden":
            expr = "=1.2+B2*0+D2*0"
        elif kind == "position":
            spec["_links"]["C3"] = link
        elif kind == "name":
            spec["_links"]["C2"] = replace(link, key="row1_power")
        elif kind == "input":
            spec["rows"][1][1] = "{{v2:as(A)}}"
        elif kind == "row":
            spec["rows"][1][0] = "Y40"
        elif kind == "literal":
            spec["rows"][1][1] = 60.125
        elif kind == "empty":
            spec["_links"].clear()
        elif kind == "label":
            spec["rows"][0][2] = "Power (kW)"
        if expr != link.formula:
            spec["_links"]["C2"] = replace(link, formula=Formula(expr))

    monkeypatch.setattr(worksheet, "bind", wrong)
    assert f.proposal(p.io, p.budget, "E") is None
    assert changed == [DEST]
    assert not p.saved and not m.promoted and m.files == sources()


@pytest.mark.asyncio
async def test_plain_schedule_does_not_claim_an_editable_worksheet():
    p, m, f = await build(TEXT)
    offer = f.proposal(p.io, p.budget, "E")
    view = json.loads(offer.preview)
    assert "worksheet_rows" not in view
    assert "calculated_rows" in view and not m.promoted

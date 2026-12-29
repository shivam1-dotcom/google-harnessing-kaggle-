"""An explicit live calculation layout must keep source units, IDs and order."""

import json
from io import BytesIO

import pytest
from openpyxl import load_workbook

from axiom.repair import RejectedMethod
from axiom.schedules import Schedule
from tests.simulator import Evaluator, Model, call, server
from tests.test_live_workbooks import request, setup
from tests.test_schedules import CORRECT, EXPECTED, TEXT, UPDATES, build, sources

ROW = "Asset ID,Power (W)"
EXCEL = "Asset ID,Current (mA),Power (W),Voltage [mV]"
PROMPT = TEXT.replace(
    ROW,
    "Table header\n"
    + ROW
    + "\nSheet columns\n"
    + EXCEL
    + "\nPlease calculate all results using Excel formulas from the input cells in that row.",
)
DEST = "/app/workbook.xlsx"


@pytest.mark.asyncio
async def test_named_reordered_inputs_feed_exact_row_formulas():
    p, m, form = await build(PROMPT)
    assert isinstance(form, Schedule)
    option = form.proposal(p.io, p.budget, p.policy)
    view = json.loads(option.preview)
    assert view["worksheet_headers"] == EXCEL.split(",")
    assert view["live_formulas"] == ["power"]
    assert option.restore(form) == CORRECT and not m.promoted
    p.plan(**form.compile(CORRECT))
    await p.first_save(dependencies=form.versions)
    await p.audit()
    assert not p.report()["unresolved"] and p.saved["/app/values.csv"] == EXPECTED
    assert len([c for c in p.checks if "/formula/" in c.key]) == 3
    for cached in (True, False):
        b = load_workbook(BytesIO(p.saved[DEST]), data_only=cached)
        try:
            sheet = b["Station"]
            assert list(sheet.values)[0] == tuple(EXCEL.split(","))
            for i, (tag, ma, w, mv) in enumerate(
                [("Y4", 60, 1.2, 20000), ("004", 300, 3.6, 12000), ("Y40", 600, 3, 5000)], 2
            ):
                row = list(sheet.values)[i - 1]
                assert (row[0], row[1], row[3]) == (tag, ma, mv)
                if cached:
                    assert row[2] == pytest.approx(w)
                else:
                    assert row[2].startswith("=") and f"B{i}" in row[2] and f"D{i}" in row[2]
        finally:
            b.close()
    assert len(m.promoted) == 3
    assert all(m.files[k] == v for k, v in sources().items())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault",
    [
        "duplicate",
        "dimension",
        "absent",
        "unlabelled",
        "order",
        "guard",
        "ambiguous",
        "text",
        "absolute",
        "syntax",
        "prose",
        "list",
        "unplaced",
        "table",
        "another",
        "formula",
        "other",
        "ambiguous_role",
        "withhold",
        "malformed",
    ],
)
async def test_unavailable_layout_returns_control_without_writing(fault):
    inputs = sources()
    variants = {
        "duplicate": PROMPT.replace(EXCEL, EXCEL + ",Voltage (V)"),
        "dimension": PROMPT.replace("Current (mA)", "Current (m)"),
        "absent": PROMPT.replace(",Voltage [mV]", ""),
        "unlabelled": PROMPT.replace("Current (mA)", "Current"),
        "order": PROMPT + "\nSort in ascending order.",
        "guard": PROMPT + "\nOnly if a manager reviews this.",
        "ambiguous": PROMPT + "\nCreate additional columns for subsequent calculations.",
        "text": PROMPT + "\nKeep formula cells static.",
        "absolute": PROMPT + "\nBegin in cell A5.",
        "syntax": PROMPT.replace("Current (mA)", "Current (mA) {1}"),
        "prose": PROMPT + "\nJustify every design decision in the report.",
        "list": PROMPT.replace("Table header", "TSV header"),
        "unplaced": PROMPT.replace("Sheet columns", ""),
        "table": PROMPT.replace("Table header", "Table header\nAdditional"),
        "another": PROMPT + "\nWorksheet header\n" + EXCEL,
        "formula": PROMPT.replace("Please calculate", "Do not calculate"),
        "other": PROMPT.replace("Power (W),Voltage", "Power (kW),Voltage"),
        "ambiguous_role": PROMPT.replace("Voltage [mV]", "Drop [mV]"),
        "withhold": PROMPT + "\nNever open amend.json.",
        "malformed": PROMPT.replace("Current (mA)", "Current (XX)"),
    }
    p, m, form = await build(variants[fault], inputs)
    assert not form and not p.saved and not m.promoted
    if fault == "withhold":
        assert ("read", UPDATES) not in m.requests


@pytest.mark.asyncio
async def test_recheck_after_input_change_and_physical_error():
    p, m, form = await build(PROMPT)
    with pytest.raises(RejectedMethod):
        p.plan(**form.compile(dict(power="current*voltage/2")))
    p, m, form = await build(PROMPT)
    plan = form.proposal(p.io, p.budget, p.policy)
    p.plan(**form.compile(plan.restore(form)))
    m.files[UPDATES] += b" "
    with pytest.raises((ValueError, RuntimeError)):
        await p.first_save(dependencies=form.versions)
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unit,ok", [("cm", True), ("mm", True), ("m", True), ("s", False), ("W", False)]
)
async def test_printed_input_unit_separate_from_internal_unit(unit, ok):
    spec = request()
    rows = spec["outputs"][0]["rows"]
    rows[0][1] = "Length (" + unit + ")"
    rows[1][1] = "{{x:as(" + unit + ")}}"
    if not ok:
        with pytest.raises(ValueError):
            setup(spec)
        return
    p, m = setup(spec)
    await p.first_save()
    await p.audit()
    assert p.repairs == 1
    wb = load_workbook(BytesIO(m.files["/app/areas.xlsx"]), data_only=True)
    try:
        values = list(wb.active.values)[1]
        assert values[1] == {"m": 0.42, "mm": 420, "cm": 42}[unit]
        assert values[-1] == pytest.approx(354375)
    finally:
        wb.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["manual", "unoffered", "decline", "unsupported"])
async def test_editable_sheet_requires_an_explicit_method_on_disk_wire(choice):
    attempts = {
        "manual": [[call("fill_table", CORRECT, "method")], [call("finish_table", {}, "done")]],
        "unoffered": [[call("approve_schedule", {}, "bad")]],
        "decline": [[call("show_tools", {}, "abstain")]],
        "unsupported": [[call("fill_table", {"power": "voltage*current*2"}, "wrong")]],
    }[choice]
    async with (
        Model([*attempts, "No more operations.", "Nothing else.", "End."]) as model,
        server(model, "E") as url,
    ):
        ev = Evaluator(sources(), PROMPT, model, real_storage=True)
        await ev.run(url)
    prompt = model.seen[0]["messages"][1]["content"]
    assert "worksheet_headers" in prompt and "live_formulas" in prompt
    assert "calculated_rows" not in prompt
    assert {t["function"]["name"] for t in model.seen[0]["tools"]} == {"fill_table", "show_tools"}
    metrics = next(r for r in ev.logs if "tool_calls" in r)
    assert not metrics["schedule_offered"] and not metrics["schedule_accepted"]
    assert all(ev.memory.files[k] == v for k, v in sources().items())
    if choice != "manual":
        assert not ev.memory.promoted
        return
    assert metrics["confirmed_relations"] == 3 and len(ev.memory.promoted) == 3
    assert ev.memory.files["/app/values.csv"] == EXPECTED
    b = load_workbook(BytesIO(ev.memory.files[DEST]))
    assert b.active["C3"].data_type == "f" and "B3" in b.active["C3"].value
    b.close()

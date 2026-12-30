"""An independently evaluated output is never silently upgraded to primary evidence."""

from __future__ import annotations

import io
import json
import zipfile
from fractions import Fraction
from xml.etree import ElementTree as ET

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.engineering import invariant
from axiom.checks.recalculation import saved_reading
from axiom.checks.sources import read_primary
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_live_workbooks import BOOK, FILES, TASK, request

OUT = "/app/balance.xlsx"
IN = "/app/input.txt"
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def stamp(raw, displays):
    """Independent caches represent what another office application left on disk."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(out, "w") as target:
        for entry in source.infolist():
            body = source.read(entry)
            if entry.filename.startswith("xl/worksheets/sheet"):
                page = int(entry.filename.split("sheet")[-1][:-4])
                root = ET.fromstring(body)
                for elem in root.iter(NS + "c"):
                    mark = (page, elem.attrib["r"])
                    if mark in displays:
                        assert elem.find(NS + "f") is not None
                        elem.find(NS + "v").text = str(displays[mark])
                body = ET.tostring(root)
            target.writestr(entry, body)
    return out.getvalue()


def sample(expression="=E2-F2", *, displays=None, auxiliary="=A1-A2", hide=False):
    w = openpyxl.Workbook()
    t = w.active
    t.title = "Balance"
    t.append(["ID", "Frame", "t [s]", "time [s]", "in [kg/s]", "out [kg/s]", "net [kg/s]", "Unit note"])
    t.append(["P-01", "Grid", 120, 120, 3.5, 1.25, expression, "kg/s"])
    s = w.create_sheet("Readings")
    s.append([3.5])
    s.append([1.25])
    s.append([auxiliary])
    if hide:
        s.sheet_state = "hidden"
    blob = io.BytesIO()
    w.save(blob)
    w.close()
    return stamp(blob.getvalue(), displays) if displays else blob.getvalue()


def table():
    return dict(
        method="mass_balance",
        columns=dict(
            time="t [s]",
            sample_time="time [s]",
            inflow="in [kg/s]",
            outflow="out [kg/s]",
            storage_rate="net [kg/s]",
        ),
        sheet="Balance",
        applicable=True,
        id_column="ID",
        expected_ids=["P-01"],
        frame_column="Frame",
        frame="Grid",
    )


def question(*, direct=False):
    loc = {"cell": "G2", "unit_cell": "H2"} if direct else {"match": {"ID": "P-01"}}
    return dict(
        inputs=[dict(key="a", unit="kg/s", sources=[dict(path=IN, field="net")])],
        formula="a",
        output=dict(path=OUT, field="net [kg/s]", sheet="Balance", **loc),
        unit_label="kg/s",
        frame="Grid",
    )


BASE = b"Net: 2.25 kg/s\nFrame: Grid\n"


@pytest.mark.parametrize(
    "kind",
    [
        "live",
        "internal",
        "sum",
        "stored",
        "range",
        "hidden",
        "cycle",
        "missing",
        "foreign",
        "wrong",
        "cached",
        "stale-precursor",
        "unstable",
        "wrong-maximum",
        "unsupported",
        "text",
        "error",
        "bad-display",
    ],
)
@pytest.mark.asyncio
async def test_simultaneous_numerical_and_physical_review(kind):
    other = "=Readings!A3"
    raw = {
        "live": lambda: sample(),
        "internal": lambda: sample(other),
        "sum": lambda: sample("=SUM(Readings!A1:A2)-2*F2"),
        "stored": lambda: sample(other, displays={(1, "G2"): 2.25, (2, "A3"): 2.25}),
        "range": lambda: sample("=SUM(Readings!A1:A400000)"),
        "hidden": lambda: sample("=Readings!A1-F2", hide=True),
        "cycle": lambda: sample(other, auxiliary="=Balance!G2"),
        "missing": lambda: sample("=Other!A1"),
        "foreign": lambda: sample("='[external.xlsx]Sheet1'!A1"),
        "wrong": lambda: sample("=E2+F2"),
        "cached": lambda: sample("=E2+F2", displays={(1, "G2"): 2.25}),
        "stale-precursor": lambda: sample(other, displays={(2, "A3"): 2.21}),
        "unstable": lambda: sample("=(1E20+E2-F2)-1E20"),
        "wrong-maximum": lambda: sample("=MAX(E2:F2)"),
        "unsupported": lambda: sample("=MEDIAN(E2:F2)"),
        "text": lambda: sample("='Balance'!A2"),
        "error": lambda: sample("=1/0"),
        "bad-display": lambda: sample(displays={(1, "G2"): 77}),
    }[kind]()
    expected = (
        State.PASS
        if kind in {"live", "internal", "sum", "stored"}
        else State.FAIL
        if kind in {"wrong", "wrong-maximum"}
        else State.UNKNOWN
    )
    values = invariant(raw, OUT, **table())
    if expected == State.PASS:
        assert all(c.state == expected for c in values)
        assert any(OUT + "#Balance!G2" in c.evidence for c in values)
    else:
        assert any(c.state == expected for c in values)
    for mode in (True, False):
        ask = question(direct=mode)
        app, m = project({IN: BASE, OUT: raw}, "Read input.txt and check balance.xlsx.", "E")
        app.io.parsed = {}
        for _ in range(2):
            event = await audit_claim(app.io, **ask)
            assert event.check.state == expected
            if event.check.state == State.PASS:
                assert OUT + "#Balance!G2" in event.check.evidence
            # A warm verified-cell cache must not change primary-source policy.
            with pytest.raises(ValueError):
                read_primary(raw, ask["output"], cache=app.io.parsed)
        assert m.files == {IN: BASE, OUT: raw} and not m.promoted


def test_exact_repeating_rational_is_never_replaced_by_display():
    raw = sample("=2/3")
    value = saved_reading(raw, question()["output"], cache={})
    assert value.value == Fraction(2, 3)
    assert value.computed.binary != value.computed.exact
    assert value.computed.display is None


@pytest.mark.asyncio
async def test_recomputed_claim_is_bound_to_the_complete_output_version():
    valid = sample()
    changed = sample("=E2+F2")
    app, m = project({IN: BASE, OUT: valid}, "Read input.txt and check balance.xlsx.", "E")
    app.io.parsed = {}
    for data, state in [(valid, State.PASS), (changed, State.FAIL), (valid, State.PASS)]:
        m.files[OUT] = data
        event = await audit_claim(app.io, **question())
        assert event.check.state == state
    assert not m.promoted


@pytest.mark.parametrize("tol,state", [(0, State.UNKNOWN), (1e-14, State.PASS)])
@pytest.mark.asyncio
async def test_absolute_tolerance_applies_to_display_and_binary_results(tol, state):
    app, _ = project(
        {IN: BASE, OUT: sample("=2.25+64*(0.1+0.2-0.3)")}, "Read input.txt and check balance.xlsx.", "E"
    )
    event = await audit_claim(app.io, **question(), tolerance=tol)
    assert event.check.state == state


@pytest.mark.parametrize("kind", ["exact", "float", "display"])
def test_small_difference_cannot_flip_setback_approval(kind):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Plot"
    variables = "west east south north x_min x_max y_min y_max setback".split()
    columns = {key: key + " [m]" for key in variables}
    ws.append(["id", "frame", *columns.values()])
    expr = "=12+64*(0.1+0.2-0.3)" if kind == "float" else "=D2-K2"
    ws.append(["Tower", "Bay1", 0, 13, 0, 8, 1, expr, 1, 7, 1])
    data = io.BytesIO()
    wb.save(data)
    wb.close()
    raw = data.getvalue()
    if kind == "display":
        raw = stamp(raw, {(1, "H2"): 12.0000000000001})
    checks = invariant(
        raw,
        OUT,
        "rectangular_clearance",
        columns,
        applicable=True,
        sheet="Plot",
        id_column="id",
        expected_ids=["Tower"],
        frame="Bay1",
        frame_column="frame",
    )
    if kind == "exact":
        assert all(c.state == State.PASS for c in checks)
    else:
        assert any(c.state == State.UNKNOWN and "rounding" in c.observed for c in checks)


@pytest.mark.asyncio
async def test_generated_linked_workbook_reopens_as_an_independent_claim_on_disk():
    claim = dict(
        inputs=[{k: v for k, v in t.items() if k != "value"} for t in request()["inputs"]],
        formula="y*x",
        unit_label="m2",
        output=dict(path=BOOK, sheet="Area", field="Area (m2)", match={"Tag": "04"}),
    )
    script = [
        [call("linked_outputs", request(), "calc")],
        [call("verify_claim", claim, "claim")],
        "Finished.",
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(FILES, TASK, model, real_storage=True)
        await ev.run(url)
    msg = model.seen[2]["messages"][-1]["content"]
    assert "PASS" in msg and "Area!D2" in msg and "0.315" in msg
    assert all(ev.memory.files[k] == v for k, v in FILES.items())


@pytest.mark.asyncio
@pytest.mark.parametrize("valid", [True, False])
async def test_inspecting_an_external_book_uses_the_table_and_claim_paths_without_writing(valid):
    src = {OUT: sample("=E2-F2" if valid else "=E2+F2"), IN: BASE}
    script = [
        [call("check_table", {"path": OUT, **table()}, "table")],
        [call("verify_claim", question(), "claim")],
        "Review complete.",
        "Report the unresolved rate discrepancy. Leave the original intact.",
        "No edit.",
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(
            src,
            "Inspect balance.xlsx against input.txt. Reconcile vessel rates. Do not edit the files.",
            model,
            real_storage=True,
        )
        await ev.run(url)
    for i in (1, 2):
        msg = model.seen[i]["messages"][-1]["content"]
        assert ("PASS" if valid else "FAIL") in msg, json.dumps(msg)[:300]
        assert "Balance!G2" in msg
    assert not ev.memory.promoted and all(ev.memory.files[k] == v for k, v in src.items())
    assert bool(ev.logs[-1]["check_failures"]) is (not valid)

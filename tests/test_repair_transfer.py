"""Governing measurements can be missed even with consistent, dimensioned drafts.

A revised exchanger coefficient in a different scale changes the heat rate and
the shift energy together. The same earlier issue can also spoil an already
correct draft. Exercise discovery, the independent claim and actual publication.
"""

import json

import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.engineering import measure
from axiom.checks.sources import read_primary
from axiom.checks.template import label
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

BRIEF = (
    "Read survey.csv, update.json and duty.txt. Use the approved issue for HX-07b. "
    "Write rate.csv, shift.txt, record.md and hours.txt."
)
BASE = "/app/survey.csv"
PEER = "/app/update.json"
RATE = "/app/rate.csv"
SHIFT = "/app/shift.txt"
RECORD = "/app/record.md"
HOURS = "/app/hours.txt"
CHANGED = {RATE, SHIFT, RECORD}
TAG = "HX-07b"
LOC = {"path": "survey.csv", "field": "U [W/(m2*K)]", "match": {"Asset ID": TAG}}


def exchanger(draft=280, *, heading="U (kW/(m²·K))", match=True):
    row = {
        "asset_id": TAG,
        heading: "0.375",
        "revision": "D3",
        "supersedes": "Z8",
        "status": "approved",
    }
    files = {
        BASE: b"Asset ID,U [W/(m2*K)],revision,status\nHX-07b,280,Z8,approved\n",
        PEER: json.dumps({"register": [row]}).encode(),
        "/app/duty.txt": b"area: 4 m2\nrise: 12 K\nshift: 5 h\n",
    }
    loc = LOC.copy()
    if not match:
        del loc["match"]
    inputs = [dict(key="coef", unit="W/(m2*K)", value=draft, sources=[loc])]
    for field, value, unit in [("area", 4, "m2"), ("rise", 12, "K"), ("shift", 5, "h")]:
        inputs.append(
            dict(key=field, value=value, unit=unit, sources=[dict(path="duty.txt", field=field)])
        )
    return files, dict(
        inputs=inputs,
        calculations=[
            dict(key="energy", expression="power*shift", unit="kWh"),
            dict(key="power", expression="coef*area*rise", unit="kW"),
        ],
        outputs=[
            dict(path="rate.csv", rows=[["power [kW]"], ["{{power}}"]]),
            dict(path="shift.txt", text="Energy: {{energy}} kWh"),
            dict(path="record.md", text="U {{coef}} {{coef:unit}}, load {{power}} kW"),
            dict(path="hours.txt", text="Shift {{shift}} h"),
        ],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("draft", [280, 375])
async def test_grouped_unit_successor_can_correct_or_protect_three_deliveries(draft):
    files, plan = exchanger(draft)
    p, mem = project(files, BRIEF, "E")
    report = await p.run(**plan)
    assert mem.files[RATE] == b"power [kW]\n18\n"
    assert mem.files[SHIFT] == b"Energy: 90 kWh\n"
    assert mem.files[RECORD] == b"U 375 W/(m2*K), load 18 kW\n"
    assert set(report["changed"]) == (CHANGED if draft != 375 else set())
    assert not report["unresolved"] and not report["stale"]
    assert [raw for _, path, raw in mem.promoted if path == HOURS] == [b"Shift 5 h\n"]
    assert all(mem.files[k] == v for k, v in files.items())
    assert p.observers[PEER] == {"coef"}
    assert p.facts["coef"].lineage == tuple(
        r.source.id for r in p.evidence["coef"] if r.source.path == PEER
    )


@pytest.mark.asyncio
async def test_independent_check_catches_stale_load_despite_changed_unit_spelling():
    files, plan = exchanger()
    p, mem = project({**files, SHIFT: b"Energy: 67.2 kWh\n"}, BRIEF, "E")
    check = await audit_claim(
        p.io, plan["inputs"], "coef*rise*area*shift", dict(path=SHIFT, field="Energy"), "kWh"
    )
    assert check.check.state == State.FAIL and check.check.expected == "90"
    assert not mem.promoted


def test_grouped_heading_cannot_hide_a_thousandfold_conflict():
    raw = "tag,U (W/(m²·K)),Unit\nE,0.375,kW/(m2*K)\n".encode()
    with pytest.raises(ValueError, match="disagree"):
        read_primary(raw, dict(path="sheet.csv", field="U (W/(m²·K))", match={"tag": "E"}))


@pytest.mark.asyncio
async def test_unfiltered_single_row_cannot_overrule_an_identified_replacement():
    # A unique row can identify a conflicting peer, but the absent selector
    # does not authorize automatically retargeting the original location.
    files, plan = exchanger(375, heading="U [kW/(m2*K)]", match=False)
    p, mem = project(files, BRIEF, "E")
    report = await p.run(**plan)
    assert not report["repairs"] and mem.step == 1
    assert mem.files[SHIFT] == b"Energy: 90 kWh\n"
    assert [(c["key"], c["state"]) for c in report["unresolved"]] == [("source/coef", "UNKNOWN")]


@pytest.mark.parametrize(
    "caption,unit,base",
    [
        ("Specific heat (kJ/(kg·K))", "J/kg/K", 1000),
        ("Conductivity (kW / (m * K))", "W/(m*K)", 1000),
        ("Flux [W/(m²·K)]", "W/(m2*K)", 1),
    ],
)
def test_primary_table_and_worksheet_checks_agree_on_the_complete_unit(caption, unit, base):
    from openpyxl import Workbook

    data = json.dumps([{"Tag": "ZX", caption: 3}]).encode()
    entry = read_primary(data, dict(path="data.json", field=caption, match={"Tag": "ZX"}))
    book = Workbook()
    try:
        assert label(book.active.cell(1, 1, caption)) == entry.unit
    finally:
        book.close()
    assert measure({caption: 3}, caption, unit) == 3 * base
    if base != 1:
        with pytest.raises(ValueError, match="disagree"):
            measure({caption: 3, caption + "_unit": unit}, caption, unit)


@pytest.mark.asyncio
@pytest.mark.parametrize("draft", [280, 375])
async def test_compound_issue_at_the_worker_boundary(draft):
    files, plan = exchanger(draft)
    steps = [[call("linked_outputs", plan, "load")], "Finished.", "Checked.", "Reviewed."]
    async with Model(steps) as script, server(script, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        ev = Evaluator(files, BRIEF, script, real_storage=True)
        await ev.run(url)
    assert ev.memory.files[RATE] == b"power [kW]\n18\n"
    assert ev.memory.files[SHIFT] == b"Energy: 90 kWh\n"
    assert ev.memory.files[RECORD] == b"U 375 W/(m2*K), load 18 kW\n"
    assert all(ev.memory.files[k] == v for k, v in files.items())
    assert {k for step, k, _ in ev.memory.promoted if step > 1} == (CHANGED if draft == 280 else set())
    audit = next(row for row in ev.logs if row["event"] == "source_audit")
    assert audit["regenerated"] == (3 if draft == 280 else 0)
    assert ev.logs[-1]["check_failures"] == ev.logs[-1]["unknown_checks"] == 0

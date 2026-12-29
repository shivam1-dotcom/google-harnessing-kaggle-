"""Multi-record engineering schedules use one physical decision per quantity and per ID."""

from __future__ import annotations

import io
import json
from dataclasses import replace

import pytest
from openpyxl import Workbook, load_workbook

from axiom.checks import State
from axiom.checks.relations import COMPLEX
from axiom.forms import prepare
from axiom.render import material
from axiom.repair import Regression, RejectedMethod
from axiom.schedules import Schedule
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

SOURCE = "/app/readings.csv"
UPDATES = "/app/amend.json"
BASE = b"Asset ID,Voltage (V),Current (mA),Revision,Status\nY4,20,60,A,approved\n004,10,800,A,approved\nY40,5,600,A,approved\n"
REVISION = {
    "Asset ID": "004",
    "Current [A]": "0.3",
    "Voltage [mV]": "12000",
    "revision": "B",
    "status": "approved",
    "supersedes": "A",
}
TEXT = """Read readings.csv and amend.json. Use the approved revisions and explicit supersession.
Compute the input power for a steady ideal DC load at constant voltage and current.
Write values.csv, workbook.xlsx and report.md. Use a single sheet named Station.
Use one row per Asset ID in the order of readings.csv.
Asset ID,Power (W)
List the results and governing revision in the note."""
CORRECT = {"power": "voltage*current"}
EXPECTED = b"Asset ID,Power (W)\nY4,1.2\n004,3.6\nY40,3\n"


def amended(*rows):
    return json.dumps({"zone": {"records": rows or [REVISION]}}).encode()


def sources():
    return {SOURCE: BASE, UPDATES: amended()}


async def build(text=TEXT, files=None):
    p, m = project(sources() if files is None else files, text, "E")
    option = await prepare(p.io, p.budget)
    return p, m, option


@pytest.mark.asyncio
async def test_nested_source_unit_change_and_visible_provenance():
    p, m, f = await build()
    assert isinstance(f, Schedule)
    assert len(f.forms) == 3
    data = f.preview()
    assert data["symbols"] == {"current": "A", "voltage": "V"}
    assert [row[0] for row in data["rows"]] == ["Y4", "004", "Y40"]
    assert data["rows"][1][-1] == ["B"]
    inputs = f.compile(CORRECT)
    p.plan(**inputs)
    assert len(p.relations) == 3
    await p.first_save(dependencies=f.versions)
    await p.audit()
    assert p.audit_complete and not p.report()["unresolved"] and not p.repairs
    assert len(p.evidence) == 6 and all(len(p.graph.outputs(k)) == 3 for k in p.facts)
    assert p.saved["/app/values.csv"] == EXPECTED
    book = load_workbook(io.BytesIO(p.saved["/app/workbook.xlsx"]))
    assert book.sheetnames == ["Station"]
    assert list(book.active.values)[2] == ("004", 3.6)
    book.close()
    assert b"Asset ID = 004\nPower = 3.6 W\nRevision = B" in p.saved["/app/report.md"]
    assert all(m.files[k] == v for k, v in sources().items())
    assert len(m.promoted) == 3
    assert all(c.state == State.PASS for c in p.physical(probe=True))
    assert "004" in f.receipt(p) and "3.6 W" in f.receipt(p)
    assert any(
        "zone" in v.source.locator and v.source.revision == "B"
        for group in p.evidence.values()
        for v in group
    )


@pytest.mark.asyncio
async def test_different_row_cannot_be_referenced_by_direct_variable():
    p, m, f = await build()
    key = next(iter(f.forms[1].inputs))
    with pytest.raises(ValueError):
        f.compile({"power": key + "*current"})
    with pytest.raises(ValueError):
        f.compile({"power": "row1_power"})
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad", ["voltage*current/2", "current*voltage*2", "voltage*current*(current/current)/3"]
)
async def test_dimensionally_valid_error_stops_before_any_output(bad):
    p, m, f = await build()
    with pytest.raises(RejectedMethod):
        p.plan(**f.compile({"power": bad}))
    assert not m.promoted and not p.saved


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["basis", "amendment", "target"])
async def test_change_between_preview_and_delivery_is_respected(change):
    p, m, f = await build()
    who = {"basis": SOURCE, "amendment": UPDATES, "target": "/app/workbook.xlsx"}[change]
    m.files[who] = b"another contributor updated this"
    p.plan(**f.compile(CORRECT))
    with pytest.raises((Regression, ValueError)):
        await p.first_save(dependencies=f.versions)
    assert m.files[who] == b"another contributor updated this"
    assert not m.promoted


@pytest.mark.asyncio
async def test_a_shared_revision_is_verified_for_every_operand():
    p, m, f = await build()
    p.plan(**f.compile(CORRECT))
    await p.first_save(dependencies=f.versions)
    spec = p.specs["/app/report.md"]
    extra = spec["common_issues"][1][1]
    assert extra not in spec["text"]
    facts = {**p.facts, extra: replace(p.facts[extra], revisions=("R4",))}
    with pytest.raises(ValueError, match="single governing"):
        material(spec, facts)
    assert m.files["/app/values.csv"] == EXPECTED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "qualifier",
    [
        "Only include identifiers with a B issue.",
        "Exclude the third register entry.",
        "Sort ascending by power.",
        "Use three decimal places.",
        "If authorized, create a draft.",
        "Append results to the template.",
        "Provide live Excel formulas.",
        "Use a pivot table.",
        "Use 4 data rows.",
        "Give the highest value in the note.",
        "Use the net output after conversion.",
        "Read an extra file raw.bin.",
        "Never inspect readings.csv.",
        "Write evidence.pdf.",
        "Send the result to dispatch.",
        "Use parallel branches.",
        "Explain power factor correction.",
        "Include a chart.",
        "Use separate sheets.",
        "Preserve the missing record if requested.",
    ],
)
async def test_unsupported_constraints_keep_ordinary_tools(qualifier):
    p, m, f = await build(TEXT + "\n" + qualifier)
    assert f is None and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "update",
    [
        dict(REVISION, revision="J9", supersedes=""),
        dict(REVISION, **{"Asset ID": "4"}),
        dict(REVISION, **{"Asset ID": "004 "}),
        dict(REVISION, **{"Asset ID": "Y400"}),
        dict(REVISION, **{"Current [A]": "=2+5"}),
        dict(REVISION, **{"Voltage [mV]": "-7000"}),
        dict(REVISION, status="invalid"),
        dict(REVISION, revision="A"),
        dict(REVISION, **{"Current [A]": None}),
        dict(REVISION, **{"Area [m2]": "4"}),
        dict(REVISION, **{"Tag": "Q"}),
        dict(REVISION, **{"extra": []}),
    ],
)
async def test_no_mixed_authority_ambiguity_or_nongoverning_fields(update):
    p, m, f = await build(files={SOURCE: BASE, UPDATES: amended(update)})
    assert f is None and not m.promoted


@pytest.mark.asyncio
async def test_same_identity_repeated_or_record_disappears():
    for name, raw in (
        (SOURCE, BASE + b"Y40,15,400,A,approved\n"),
        (UPDATES, amended(REVISION, REVISION)),
        (SOURCE, BASE.split(b"004,")[0]),
    ):
        p, m, f = await build(files={**sources(), name: raw})
        assert f is None and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["clean", "formula", "extra", "bad_zip", "duplicate"])
async def test_independent_sheet_input_requires_unambiguous_visible_values(mode):
    book = Workbook()
    sheet = book.active
    sheet.title = "Source"
    sheet.append(list(REVISION))
    row = list(REVISION.values())
    if mode == "formula":
        row[1] = "=0.3"
    sheet.append(row)
    if mode == "duplicate":
        sheet.append(row)
    if mode == "extra":
        book.create_sheet("Cover").append(["desk", "X"])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue() if mode != "bad_zip" else b"missing"
    p, m, f = await build(
        TEXT.replace("amend.json", "amend.xlsx"), {SOURCE: BASE, "/app/amend.xlsx": raw}
    )
    if mode != "clean":
        assert f is None
    else:
        p.plan(**f.compile(CORRECT))
        await p.first_save(dependencies=f.versions)
        await p.audit()
        assert f.receipt(p)
        assert m.files["/app/values.csv"] == EXPECTED


@pytest.mark.asyncio
async def test_40_independent_mixed_precision_rows():
    raw = b"tag,voltage (V),current (mA)\n" + b"".join(
        f"{i:04d},{i + 1},5\n".encode() for i in reversed(range(40))
    )
    text = """Read feed.csv. A steady ideal DC load operates at constant voltage and current.
Calculate input power. Write levels.tsv in source order, one row for each tag.
Tag\tPower (mW)"""
    p, m, f = await build(text, {"/app/feed.csv": raw})
    assert len(f.forms) == 40
    p.plan(**f.compile(CORRECT))
    await p.first_save(dependencies=f.versions)
    await p.audit()
    assert not p.report()["unresolved"]
    assert len(p.relations) == 40
    assert m.files["/app/levels.tsv"].splitlines()[1:] == [
        f"{i:04d}\t{5 * (i + 1)}".encode() for i in reversed(range(40))
    ]


@pytest.mark.parametrize(
    "clause",
    [
        "The line load starts at the nearest joint.",
        "Start the loading midway.",
        "The load starts before the support.",
    ],
)
def test_start_of_load_is_distinct_from_start_of_paragraph(clause):
    assert COMPLEX.search(clause)
    assert not COMPLEX.search("Start each paragraph with its identification.")


@pytest.mark.asyncio
async def test_real_entry_still_requires_an_explicit_choice():
    script = [[call("fill_table", CORRECT, "apply")], [call("finish_table", {}, "review")], "done"]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(sources(), TEXT, model, real_storage=True)
        final = await ev.run(url)
    assert ev.memory.files["/app/values.csv"] == EXPECTED
    assert all(ev.memory.files[k] == v for k, v in sources().items())
    assert "004" in final and "3.6 W" in final
    assert any(r.get("event") == "source_audit" for r in ev.logs)


@pytest.mark.asyncio
async def test_expansion_cannot_commit_or_keep_pinned_record_arguments():
    script = [[call("show_tools", {}, "more")], "No change.", "No change."]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(sources(), TEXT, model, real_storage=True)
        await ev.run(url)
    names = {t["function"]["name"] for t in model.seen[1]["tools"]}
    assert {"linked_outputs", "read_file", "verify_claim"} <= names
    assert "fill_table" not in names
    assert not ev.memory.promoted

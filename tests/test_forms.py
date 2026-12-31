"""A task-local, formula-only front end must preserve the full project contract."""

from copy import deepcopy
from io import BytesIO

import pytest
from openpyxl import load_workbook

from axiom.forms import describe, prepare
from axiom.repair import Regression
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

TEXT = """Read sizes.tsv, job.csv and motion.txt.
Write report.csv with this header and one data row for HT9:
Ref,Travel [m],Speed (m/s)
Create image.xlsx with an identical table in the sheet named Motion.
Write note.md giving results with units and revision IDs."""

FILES = {
    "/app/sizes.tsv": b"tag\tvalue\tunit\trevision\tstatus\nHT9\t1.7\tm\tJ3\tsuperseded\n",
    "/app/job.csv": b"tag,value,unit,revision,status,supersedes\nHT9,1870,mm,J8,approved,J3\n",
    "/app/motion.txt": b"time: 0.5 s\r\nrevision: T14\r\nstatus: approved\r\n",
}
ONLY = "Read survey.csv.\nWrite figures.tsv as one row with headers:\nTag\tPressure (kPa)\n"
TABLE = b"id,force (N),area [m2]\nY2,3500,1.75\nY5,80,0.4\n"


def at(p):
    return prepare(p.io, p.budget)


def values(form):
    return {a["field"]: k for k, a in form.catalog.items() if "value" in a}


@pytest.mark.asyncio
async def test_serve_one_call_produces_a_real_checked_project():
    # Sorted physical field and entity. Ordering of files and table columns is immaterial.
    sample, _ = project(FILES, TEXT)
    form = await at(sample)
    aliases = values(form)
    plan = {"travel": aliases["value"], "speed": "travel / " + aliases["time"]}
    script = [[call("fill_table", plan, "draft")], "Submitted."]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(FILES, TEXT, model, real_storage=True)
        await ev.run(url)
    first = model.seen[0]
    assert {t["function"]["name"] for t in first["tools"]} == {"fill_table", "show_tools"}
    assert ev.memory.files["/app/report.csv"] == b"Ref,Travel [m],Speed (m/s)\nHT9,1.87,3.74\n"
    data = ev.memory.files["/app/image.xlsx"]
    book = load_workbook(BytesIO(data))
    assert book.sheetnames == ["Motion"]
    assert list(book.active.values)[1] == ("HT9", 1.87, 3.74)
    memo = ev.memory.files["/app/note.md"].decode()
    assert all(v in memo for v in ("HT9", "J8", "T14", "Speed = 3.74 m/s"))
    assert "J3" not in memo
    assert all(ev.memory.files[p] == v for p, v in FILES.items())
    assert len(ev.memory.promoted) == 3
    assert any(log.get("event") == "source_audit" and log["checks"] > 4 for log in ev.logs)
    assert not ev.logs[-1]["model_errors"]


@pytest.mark.asyncio
async def test_restore_entire_catalog_without_saving():
    script = [[call("show_tools", {}, "all")], "No change.", "No change."]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(FILES, TEXT, model)
        await ev.run(url)
    names = {t["function"]["name"] for t in model.seen[1]["tools"]}
    assert {"bash", "linked_outputs", "verify_file", "check_table"} <= names
    assert not ev.memory.promoted


@pytest.mark.asyncio
async def test_scope_requires_explicit_id_when_text_does_not_identify_a_row():
    p, mem = project({"/app/survey.csv": TABLE}, ONLY + "Assess Y2.")
    form = await at(p)
    assert "record" in form.schema["function"]["parameters"]["required"]
    variables = {a["field"]: k for k, a in form.catalog.items() if a["match"]["id"] == "Y2"}
    body = {"record": "Y2", "pressure": variables["force"] + "/" + variables["area"]}
    p.plan(**form.compile(body))
    await p.first_save(dependencies=form.versions)
    await p.audit()
    assert not p.report()["unresolved"]
    assert mem.files["/app/figures.tsv"] == b"Tag\tPressure (kPa)\nY2\t2\n"
    for record in ["Y5", "other", "=SUM(1)", "@1", "Y2\rX", "-2"]:
        with pytest.raises(ValueError):
            form.compile({**body, "record": record})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        "",
        "v000",
        "__import__('os')",
        "True",
        "36",
        "v1*0 + 100",
        "v1+9j",
        "speed * travel",
        "v1/0",
        "v1*1000",
    ],
)
async def test_unsupported_calculations_rejected_before_any_write(bad):
    p, m = project(FILES, TEXT)
    f = await at(p)
    with pytest.raises((ValueError, ArithmeticError)):
        p.plan(**f.compile(dict(travel=bad, speed="travel / " + values(f)["time"])))
    assert not m.promoted


@pytest.mark.asyncio
async def test_source_changed_during_generation_cannot_be_published():
    p, m = project({"/app/survey.csv": TABLE}, ONLY + "Assess Y2.")
    f = await at(p)
    a = {d["field"]: k for k, d in f.catalog.items() if d["match"]["id"] == "Y2"}
    p.plan(**f.compile(dict(record="Y2", pressure=a["force"] + "/" + a["area"])))
    m.files["/app/survey.csv"] += b"Y3,7,5\n"
    import taskbridge

    with pytest.raises((taskbridge.TaskError, Regression)):
        await p.first_save(dependencies=f.versions)
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        ("Read", "Do not read"),
        ("Read", "Only if I confirm, read"),
        ("Read", "Never use"),
        ("Read", "Consider inspecting"),
        ("Read", "Inspect if permitted"),
        ("Read", "Do not inspect"),
        ("Read", "You may inspect"),
        ("one data row", "several rows"),
        ("Ref,Travel", "Ref,Speed"),
        ("m/s", "rpm?"),
        ("m/s", ""),
        ("Ref,Travel", "=BAD,Travel"),
        ("and motion", "and missing"),
        ("sizes.tsv", "drawing.dxf"),
        ("report.csv", "report.docx"),
        ("Write note.md", "Email the client. Write note.md"),
        ("named Motion", "named Invalid/Name"),
    ],
)
async def test_fall_back_on_ambiguous_scope_or_structure(change):
    p, m = project(FILES, TEXT.replace(*change))
    assert not await at(p)
    if change[0] == "Read":
        assert not m.requests


@pytest.mark.asyncio
async def test_inspect_reads_only_the_named_opening_list():
    # An explicit, unconditional list grants the same scope as Read.
    sources = {**FILES, "/app/irrelevant.txt": b"unrelated"}
    p, m = project(sources, TEXT.replace("Read", "Inspect"))
    f = await at(p)
    assert f and set(values(f)) == {"value", "time"}
    assert {path for op, path in m.requests if op == "read"} == set(FILES)
    assert set(f.versions) == set(FILES)
    assert m.files == sources and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        b"time: 0.5 s\ntime: 1 s\n",
        b"time: 0.5 s\ntime: TBD\n",
        b"time: 0.5 unknown\n",
        b"status: approved\nstatus: withdrawn\ntime: 0.5 s\n",
        b"\xff",
        pytest.param(b"x" * 85000, id="oversized"),
    ],
)
async def test_ambiguous_or_unparsed_measurements_never_become_an_answer(data):
    p, m = project({**FILES, "/app/motion.txt": data}, TEXT)
    assert not await at(p)
    assert not m.promoted


@pytest.mark.asyncio
async def test_explicit_agreement_converted_but_conflict_has_no_numeric_form():
    files = deepcopy(FILES)
    files["/app/sizes.tsv"] = files["/app/sizes.tsv"].replace(b"superseded", b"approved")
    files["/app/job.csv"] = files["/app/job.csv"].replace(b",J3\n", b",\n")
    p, m = project(files, TEXT)
    assert not await at(p)
    files["/app/sizes.tsv"] = files["/app/sizes.tsv"].replace(b"1.7", b"1.87")
    p, m = project(files, TEXT)
    f = await at(p)
    assert len(f.catalog) == 2
    assert sorted(a["issues"] for a in f.catalog.values()) == [["J3", "J8"], ["T14"]]


@pytest.mark.asyncio
async def test_disconnected_names_do_not_depend_on_source_sort_order():
    a, _ = project(FILES, TEXT)
    files = {k.replace("job", "zz"): v for k, v in FILES.items()}
    b, _ = project(files, TEXT.replace("job", "zz"))
    assert values(await at(a)) == values(await at(b))
    assert describe(a.io.contracts).headings == ["Ref", "Travel [m]", "Speed (m/s)"]


@pytest.mark.parametrize(
    "instruction",
    [
        "Two rows, including the header.",
        "Use 2 rows total including headings.",
        "Use the same two rows, including headers, on the worksheet.",
        "Two rows, with one header and one data row.",
    ],
)
def test_counted_headers_are_not_a_second_result(instruction):
    p, _ = project(FILES, TEXT + "\n" + instruction)
    assert describe(p.io.contracts).record == "HT9"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instruction",
    [
        "Two rows in the table, plus headers.",
        "Use three data rows, including headers.",
        "Use 10 rows including headers.",
        "Prepare a single file for each member.",
        "Do not read motion.txt.",
    ],
)
async def test_actual_additional_rows_and_restrictions_require_manual_review(instruction):
    p, _ = project(FILES, TEXT + "\n" + instruction)
    assert not await at(p)


@pytest.mark.asyncio
async def test_untrusted_measurement_label_cannot_inject_a_variable_into_a_note():
    p, _ = project({**FILES, "/app/motion.txt": b"{{travel}}: 0.5 s\nrevision: T9\n"}, TEXT)
    assert not await at(p)

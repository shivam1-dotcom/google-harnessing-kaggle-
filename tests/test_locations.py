"""Real positions, versioned evidence and genuinely optional guidance."""

import json
from io import BytesIO

import pytest

import taskbridge
from axiom.checks import State
from axiom.control import Budget
from axiom.locations import build, locate, prepare_locations, request
from axiom.requirements import Contracts
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

DATA = b"Item\tColour\nF-01\tgreen\nF-014\tpurple\nF-01\tblue\n"
INPUT = "/app/pipe.tsv"
TASK = "Inspect pipe.tsv. For asset ID F-01, list each Colour in order. Write colours.txt."
OUTPUT = "/app/colours.txt"
WRITE = [call("write_file", {"path": "colours.txt", "content": "green\nblue\n"}, "decide")]


def assemble(text=TASK, files=None):
    c = Contracts.parse(text, "/app")
    return build(c, request(c), files or {INPUT: DATA})


@pytest.mark.parametrize("keyword", ["Inspect", "Read", "Examine", "Consult"])
@pytest.mark.parametrize(
    "entity",
    [
        "tag F-01",
        "identifier F-01",
        "member F-01",
        "ID: F-01",
        "ID 'F-01'",
        "asset F-01",
        "circuit F-01",
    ],
)
def test_located_table_is_a_reference_not_a_decision(keyword, entity):
    r = assemble(TASK.replace("Inspect", keyword).replace("asset ID F-01", entity))
    assert r.count == 2 and r.output == OUTPUT
    assert list(r.versions) == [INPUT] and len(r.versions[INPUT]) == 64
    assert json.loads(r.packet)["sources"][0]["hits"] == [[2, ["F-01", "green"]], [4, ["F-01", "blue"]]]
    assert len(r.graph.links) == 2 and {op for _, op, _ in r.graph.links} == {"references"}
    assert {n.locator for n in r.graph.nodes.values() if hasattr(n, "locator")} == {
        "non-empty record 2",
        "non-empty record 4",
    }
    assert r.current(INPUT, r.versions[INPUT]).state == State.PASS
    assert r.current(INPUT, "other").state == State.FAIL
    assert r.current(INPUT, None).state == State.UNKNOWN


@pytest.mark.parametrize(
    "change",
    [
        "Do not inspect pipe.tsv.",
        "Consult pipe.tsv only if directed.",
        "Do not read the supplied file. Inspect pipe.tsv.",
        "Read pipe.tsv. Ignore the file until authorized.",
        "Inspect pipe.tsv. Inspect private.xml.",
        "Examine pipe.tsv. Also read other.bin.",
        "Inspect pipe.tsv. For component BXX-3, find its unit.",
        "Inspect pipe.tsv. Write notes.md.",
        "Inputs may contain pipe.tsv.",
        "Open pipe.tsv.",
        "Inspect pairs.pdf.",
        "Examine links.xlsx.",
        "Examine links.xlsx, sheet Bolt. Also use sheet Fastener.",
        "Read v.pdf, page 1 and 2.",
        "Inspect pipe.tsv. Skip that source.",
        "Read pipe.tsv. Use another record instead.",
        "Read pipe.tsv. It is forbidden to inspect its contents.",
    ],
)
@pytest.mark.asyncio
async def test_do_not_preload_if_permission_or_location_is_unclear(change):
    p, m = project({INPUT: DATA}, TASK.replace("Inspect pipe.tsv.", change))
    assert await prepare_locations(p.io, p.budget) is None
    assert not m.requests


@pytest.mark.parametrize(
    "source",
    [
        "F-010",
        "F-01a",
        "F-01-2",
        "F-01.ext",
        "F-01/f",
        "F-01_2",
        "prefix-F-01",
        "F-01é",
        "f-01",
    ],
)
def test_no_inexact_matches(source):
    for ext in ["txt", "csv"]:
        with pytest.raises(ValueError):
            locate(source.encode(), "note." + ext, "F-01", {})


def test_all_text_lines_and_json_object_offsets_in_user_order():
    files = {
        "/app/z.txt": "subject Δ-08.\nIgnore me\nΔ-08: 13".encode(),
        "/app/a.json": json.dumps([{"name": "other", "v": 2}, {"name": "Δ-08", "v": 16}]).encode(),
    }
    m = assemble("Read z.txt and a.json. For tag Δ-08, list results. Write note.md.", files)
    x, y = json.loads(m.packet)["sources"]
    assert list(m.versions) == list(files) and m.count == 3
    assert x["path"] == "/app/z.txt" and [k for k, _ in x["hits"]] == [1, 3]
    assert y["fields"] == ["name", "v"] and y["hits"] == [[2, ["Δ-08", 16]]]


@pytest.mark.parametrize(
    "raw", [b'[{"k":"F-01","k":"q"}]', b'[{"v":["F-01"]}]', b'{"k":"F-01"}', b"[[]]", b'[["F-01",NaN]]']
)
@pytest.mark.asyncio
async def test_nonflat_or_invalid_json_returns_control_to_worker(raw):
    p, m = project({"/app/pipe.json": raw}, TASK.replace("pipe.tsv", "pipe.json"))
    assert await prepare_locations(p.io, p.budget) is None
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["hidden", "formula", "wrongcase", "ok"])
async def test_cell_display_is_not_formula_or_sheet_authority(state):
    from openpyxl import Workbook

    wb = Workbook()
    sheet = wb.create_sheet("Pipe register")
    sheet.append(["Item", "Colour"])
    sheet.append(["F-01", "=1+9" if state == "formula" else "red"])
    if state == "hidden":
        sheet.sheet_state = "hidden"
    tmp = BytesIO()
    wb.save(tmp)
    wb.close()
    name = "pipe register" if state == "wrongcase" else "Pipe register"
    p, m = project(
        {"/app/log.xlsx": tmp.getvalue()}, TASK.replace("pipe.tsv", f'log.xlsx, sheet "{name}"')
    )
    r = await prepare_locations(p.io, p.budget)
    assert (r is not None) == (state == "ok") and not m.promoted
    if r:
        assert json.loads(r.packet)["sources"][0]["hits"] == [[2, ["F-01", "red"]]]


@pytest.mark.asyncio
async def test_no_partial_records_no_automatic_retry_or_cancel_suppression():
    p, m = project({INPUT: DATA}, TASK)
    assert await prepare_locations(p.io, Budget(4, 100000)) is None and not m.requests
    for data in (b"", b"F-01\n" * 17, b"F-01\t" + b"x" * 6000, b"other", b"\xff"):
        m.files[INPUT] = data
        assert await prepare_locations(p.io, p.budget) is None
    assert len(m.requests) == 5

    async def cancel(path):
        raise taskbridge.Cancelled

    m.read_result = cancel
    with pytest.raises(taskbridge.Cancelled):
        await prepare_locations(p.io, p.budget)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["complete", "full", "expand", "stale", "changed", "existing", "decline"]
)
async def test_real_delivery_choice_and_actual_source_version(scenario):
    files = {INPUT: DATA}

    def replace_before(request):
        ev.memory.files[INPUT] = DATA.replace(b"green", b"yellow")
        return WRITE

    def replace_after(request):
        ev.memory.files[INPUT] = DATA.replace(b"green", b"yellow")
        return "Finished."

    if scenario == "existing":
        files[OUTPUT] = b"original"
    script = []
    if scenario == "expand":
        script.append([call("show_tools", {}, "menu")])
    if scenario != "decline":
        script.append(replace_before if scenario == "stale" else WRITE)
    script += [replace_after if scenario == "changed" else "Finished.", "Withheld."]
    mode = "full" if scenario == "full" else "guided"
    async with Model(script) as model, server(model, "E", injected={"AXIOM_INTERFACE": mode}) as url:
        ev = Evaluator(dict(files), TASK, model, real_storage=scenario == "complete")
        await ev.run(url)
    new = scenario in {"complete", "expand", "full", "changed"}
    assert len(ev.memory.promoted) == int(new)
    stats = ev.logs[-1]
    assert stats["located_records"] == (0 if mode == "full" else 2)
    assert not stats["form_offered"]
    first = model.seen[0]
    if mode == "guided":
        assert (
            "green" in first["messages"][1]["content"]
            and "purple" not in first["messages"][1]["content"]
        )
        assert "green" not in first["messages"][0]["content"]
        assert {t["function"]["name"] for t in first["tools"]} == {"write_file", "show_tools"}
    if scenario == "expand":
        assert any(t["function"]["name"] == "linked_outputs" for t in model.seen[1]["tools"])
    if scenario in ("stale", "changed"):
        assert stats["source_versions_rechecked"] == 0 and stats["check_failures"] >= 1
    elif mode != "full":
        assert stats["source_versions_rechecked"] == 1
    if new:
        assert ev.memory.files[OUTPUT] == b"green\nblue\n"
    else:
        assert ev.memory.files.get(OUTPUT) == files.get(OUTPUT)
    assert len(ev.completed) == 1

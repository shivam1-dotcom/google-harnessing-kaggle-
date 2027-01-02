"""A withdrawal log can identify an issue without repeating its magnitude."""

import io
import json

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.reading import Reader
from axiom.checks.sources import resolve
from tests.fixtures import beam
from tests.memory import project
from tests.test_issue_tabs import CELL, LOC, read
from tests.test_registers import book


def schedule(kind="csv", *, name="alert", both=False, column="measurement", **change):
    data, text, plan = beam()
    for loc in plan["inputs"][0]["sources"]:
        path = "/app/" + loc["path"]
        data[path] = data[path].replace(b",value,", b",Clear span,")
        loc["field"] = "Clear span"
    row = {"ID": "bay", column: "clear SPAN", "revision": "R2", "status": "withdrawn"}
    row.update(change)
    if kind == "json":
        raw = json.dumps({"notices": [row]}).encode()
    elif kind == "xlsx":
        raw = book({"Notices": row})
    else:
        sep = "\t" if kind == "tsv" else ","
        raw = (sep.join(row) + "\n" + sep.join(map(str, row.values())) + "\n").encode()
    filename = f"{name}.{kind}"
    data["/app/" + filename] = raw
    text = text.replace("a.csv,", f"a.csv, {filename},")
    if not both:
        plan["inputs"][0]["sources"].pop()
    return data, text, plan


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["withdrawn", "cancelled", "void", "superseded", "draft"])
@pytest.mark.parametrize("name", ["00", "zz"])
@pytest.mark.parametrize("kind", ["csv", "tsv", "xlsx", "json"])
async def test_omitted_measurement_notice_disputes_a_release_without_providing_a_number(
    kind, name, status
):
    data, text, plan = schedule(kind, name=name, status=status)
    worker, mem = project(data, text, "E")
    rows, partial = await Reader(worker.io, worker.budget).gather(
        plan["inputs"][0]["sources"], ("/app/schedule.xlsx",)
    )
    result = resolve(rows, "m", incomplete=partial)
    assert result.state == State.UNKNOWN and not result.proven and result.exact is None
    assert "notice" in result.reason and not partial
    assert {r.source.path for r in rows} == {"/app/a.csv", "/app/z.csv"}
    assert len(rows) == 2 and result.independent_count == 2
    assert len(mem.requests) == len(set(mem.requests))
    assert not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("column", ["measurement", "Field"])
@pytest.mark.parametrize("both", [True, False])
async def test_authority_and_graph_retain_both_references_without_inventing_an_alternative(
    policy, column, both
):
    data, text, plan = schedule(column=column, both=both)
    worker, mem = project(data, text, policy)
    result = await worker.run(**plan)
    assert result["unresolved"] and not worker.repairs and not worker.changed
    assert b"48 kN" in mem.files["/app/memo.md"]
    assert all(mem.files[k] == v for k, v in data.items())
    (check,) = [c for c in worker.checks if c.key == "source/L"]
    assert check.state == State.UNKNOWN and "notice" in check.reason
    graph = worker.graph
    sources = {graph.nodes[k].path: graph.nodes[k] for k in check.evidence}
    notice = sources["/app/alert.csv"]
    release = sources["/app/a.csv"]
    assert notice.status == "withdrawn" and notice.revision == release.revision == "R2"
    assert "clear span" in notice.locator.casefold() and "bay" in notice.locator
    a, b = sorted([release.id, notice.id])
    assert (a, "conflicts-with", b) in graph.links
    assert graph.review_outputs(notice.id) == tuple(sorted(check.outputs))
    assert notice.id in graph.compact()["facts"]["L"][-1]
    assert len(worker.facts["L"].alternatives) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["csv", "json", "xlsx"])
@pytest.mark.parametrize(
    "change",
    [
        dict(ID="Bay"),
        dict(revision="R20"),
        dict(measurement="clear height"),
        dict(status="approved"),
        dict(ID="east-bay"),
        dict(measurement="span"),
        dict(revision="r2"),
    ],
)
async def test_precise_scope_is_required_and_a_positive_notice_alone_is_not_a_new_reading(kind, change):
    data, text, plan = schedule(kind, **change)
    worker, mem = project(data, text, "E")
    result = await worker.run(**plan)
    assert not result["unresolved"] and worker.repairs == 1
    assert b"52 kN" in mem.files["/app/memo.md"]
    assert len(worker.evidence["L"]) == 2
    assert not any(getattr(n, "path", "") == "/app/alert." + kind for n in worker.graph.nodes.values())


@pytest.mark.asyncio
async def test_approval_log_cannot_provide_a_missing_measurement_or_link_a_chain():
    data, text, plan = schedule("json", status="approved", supersedes="R1")
    del data["/app/a.csv"]
    text = text.replace("a.csv, ", "")
    worker, mem = project(data, text, "E")
    result = await worker.run(**plan)
    assert result["unresolved"] and not worker.repairs and len(worker.evidence["L"]) == 1
    assert b"48 kN" in mem.files["/app/memo.md"]


@pytest.mark.asyncio
async def test_independent_claim_cannot_pass_when_a_peer_withdraws_it():
    data, text, plan = schedule("json")
    data["/app/site.txt"] = b"span: 6500 mm\n"
    worker, mem = project(data, text, "E")
    checked = await audit_claim(
        worker.io,
        inputs=[dict(key="L", unit="m", sources=plan["inputs"][0]["sources"])],
        formula="L",
        output={"path": "site.txt", "field": "span"},
        unit_label="mm",
    )
    assert checked.check.state == State.UNKNOWN and "notice" in checked.check.reason
    assert {getattr(v, "path", "") for v in checked.graph.nodes.values()} >= {
        "/app/alert.json",
        "/app/a.csv",
    }
    assert {checked.graph.nodes[k].path for k in checked.check.evidence} == {
        "/app/alert.json",
        "/app/a.csv",
        "/app/z.csv",
    }
    assert mem.files == data and not mem.promoted


def sibling_notices():
    return {
        "West": {"part-id": "N1", "Width": 150, "Unit": "cm", "Revision": "A", "Status": "current"},
        "Log": {"Part ID": "N1", "Field": "Width [m]", "Status": "cancelled", "Revision": "A"},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("locator", [CELL, LOC])
@pytest.mark.parametrize("change", [{}, {"Revision": "A1"}, {"Part ID": "N10"}, {"Field": "Depth"}])
async def test_sibling_sheet_notice_scoped_to_only_the_named_issue_and_measurement(locator, change):
    tables = sibling_notices()
    tables["Log"].update(change)
    verdict, rows, mem = await read(book(tables), locator)
    assert verdict.state == (State.PASS if change else State.UNKNOWN)
    assert len(rows) == 1 and len(rows[0].notices) == int(not change)
    assert verdict.independent_count == len(mem.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("hidden", ["sheet", "row", "column"])
async def test_invisible_notice_neither_approves_nor_supplies_a_printed_citation(hidden):
    wb = openpyxl.load_workbook(io.BytesIO(book(sibling_notices())))
    tab = wb["Log"]
    if hidden == "sheet":
        tab.sheet_state = "hidden"
    elif hidden == "row":
        tab.row_dimensions[2].hidden = True
    else:
        tab.column_dimensions["B"].hidden = True
    stream = io.BytesIO()
    wb.save(stream)
    wb.close()
    verdict, rows, _ = await read(stream.getvalue(), LOC)
    assert verdict.state == State.UNKNOWN and not verdict.proven
    assert len(rows) == 1 and not rows[0].notices


@pytest.mark.asyncio
@pytest.mark.parametrize("inside", [True, False])
async def test_named_json_array_joins_its_own_sibling_notices(inside):
    tables = sibling_notices()
    data = {
        "/app/source.json": json.dumps({"east": [tables["West"]], "queue": [tables["Log"]]}).encode()
    }
    p, mem = project(data, "Read source.json. Write memo.txt.", "E")
    route = ["east", "0"] if inside else ["east"]
    loc = {"path": "source.json", "json_path": route, "field": "Width", "match": {"part-id": "N1"}}
    rows, partial = await Reader(p.io, p.budget).gather([loc], ("/app/memo.txt",))
    result = resolve(rows, "m", incomplete=partial)
    assert not partial and result.state == State.UNKNOWN
    assert len(rows) == len(mem.requests) == len(rows[0].notices) == 1
    assert "queue" in rows[0].notices[0].locator


@pytest.mark.asyncio
async def test_overflow_cannot_clear_an_adverse_notice():
    data, text, plan = schedule("json")
    data["/app/alert.json"] = json.dumps(json.loads(data["/app/alert.json"])["notices"] * 65).encode()
    p, mem = project(data, text, "E")
    rows, partial = await Reader(p.io, p.budget).gather(plan["inputs"][0]["sources"], ("/app/memo.md",))
    assert partial and resolve(rows, "m", incomplete=partial).state == State.UNKNOWN
    assert not mem.promoted

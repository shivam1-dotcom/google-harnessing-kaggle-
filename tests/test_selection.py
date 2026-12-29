"""Exact register selection must not silently skip missing, repeated or calculated cells."""

import io
import json

import pytest
from openpyxl import Workbook

from axiom.checks.files import select_rows
from tests.simulator import Evaluator, Model, call, server

RAW = b"serial,hours,unit,revision,status\n007,3.5,h,S1,withdrawn\n7,0.25,h,S2,approved\n007,4,h,S3,approved\n"


def select(**args):
    return select_rows(RAW, "run.csv", **{"id_field": "serial", "ids": ["7", "007", "00"], **args})


def test_order_and_issues_are_preserved_without_arbitration():
    data = select(columns=["hours"])
    assert data["missing"] == ["00"] and data["repeated"] == ["007"]
    assert data["headings"] == ["serial", "hours", "unit", "revision", "status"]
    assert data["rows"] == [
        [2, "7", "0.25", "h", "S2", "approved"],
        [1, "007", "3.5", "h", "S1", "withdrawn"],
        [3, "007", "4", "h", "S3", "approved"],
    ]
    assert data["source_records"] == 3 and data["id_field"] == "serial"
    assert len(data["sha256"]) == 64


@pytest.mark.parametrize(
    "args",
    [
        {"ids": []},
        {"ids": ["7", "7"]},
        {"ids": ["7", ""]},
        {"ids": [7]},
        {"ids": [" 7"]},
        {"id_field": "serials"},
        {"columns": ["watts"]},
        {"columns": ["unit", "unit"]},
        {"ids": [str(i) for i in range(81)]},
        {"header_row": 0},
        {"sheet": "bogus"},
    ],
)
def test_invalid_selection_cannot_pass(args):
    with pytest.raises(ValueError):
        select(**args)


@pytest.mark.parametrize(
    "data",
    [
        b"serial,id,ID\n1,a,b\n",
        b"serial,id\n1,a,b\n",
        b"serial,id\n1\n",
        b"serial,id\n,1\n",
        b"serial,id\n7," + b"z" * 18000 + b"\n",
        b"serial,id\n" + b"7,2\n" * 160,
    ],
)
def test_rejects_incomplete_and_oversized_observations(data):
    with pytest.raises(ValueError):
        select_rows(data, "data.csv", id_field="serial", ids=["7"])


def book(id="007"):
    wb = Workbook()
    ws = wb.active
    ws.title = "Issues"
    ws.append(["Title", "Readings"])
    ws.append(["Serial", "Speed (m/s)"])
    ws.append([id, "=2+2"])
    ws.append(["A14", 3])
    data = io.BytesIO()
    wb.save(data)
    return data.getvalue()


def test_exact_worksheet_and_header_offset():
    opts = dict(sheet="Issues", header_row=2, id_field="Serial", ids=["A14"])
    got = select_rows(book(), "in.xlsx", **opts)
    assert got["rows"] == [[1 + 1, "A14", "3"]]
    assert got["sheet"] == "Issues" and got["header_row"] == 2
    for params in ({"sheet": ""}, {"ids": ["007"]}, {"header_row": 1}):
        with pytest.raises(ValueError):
            select_rows(book(), "in.xlsx", **{**opts, **params})
    with pytest.raises(ValueError):
        select_rows(book('="007"'), "in.xlsx", **opts)


@pytest.mark.asyncio
async def test_sparse_register_selection_over_the_bridge():
    data = (
        "serial\tamount\tunit\n" + "".join(f"V{i:05d}\t{i + 3}\tN\n" for i in range(10000))
    ).encode()
    args = dict(path="levels.tsv", id_field="serial", ids=["V09678", "V00362"])
    async with (
        Model([[call("table_rows", args, "select")], "done"]) as model,
        server(model, "E") as url,
    ):
        ev = Evaluator(
            {"/app/levels.tsv": data}, "Read levels.tsv and look up the requested items.", model
        )
        await ev.run(url)
    response = model.seen[1]["messages"][-1]["content"].rsplit("\nRemaining", 1)[0]
    got = json.loads(response)
    assert got["rows"] == [[9679, "V09678", "9681", "N"], [363, "V00362", "365", "N"]]
    assert got["missing"] == got["repeated"] == []
    assert len(response) < 900 and not ev.memory.promoted

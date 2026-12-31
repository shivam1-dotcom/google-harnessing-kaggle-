"""A selection can be offered before an affirmative save. It must stay optional."""

from __future__ import annotations

import io
import json

import pytest
from openpyxl import Workbook

from axiom.checks import State
from axiom.projection import RegisterRequest, Retained, SelectionOffer, prepare_selection
from axiom.requirements import Contracts
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

TASK = (
    "Read shop.csv. Extract the corrections for Slot IDs DA2, da2, 0005 in this order. "
    "Write log.tsv with columns Slot, Note, Ratio. Include the exact header and preserve literal text."
)
SRC = "/app/shop.csv"
DST = "/app/log.tsv"
TABLE = (
    "Slot,Ratio,Note,revision,status\n"
    'da2,+3.09,"East, riser",8,approved\n'
    'DA2,-0.0050,"Print ""OK""",7,approved\n'
    "0005,000.000,水道,9,approved\n"
).encode()
EXPECTED = (
    'Slot\tNote\tRatio\r\nDA2\t"Print ""OK"""\t-0.0050\r\nda2\tEast, riser\t+3.09\r\n0005\t水道\t000.000\r\n'
).encode()
KEEP = TASK + " If the destination already exists, do not overwrite it. State which file you preserved."


def bind(text):
    return RegisterRequest.bind(Contracts.parse(text, "/app"))


@pytest.mark.parametrize(
    "text",
    [
        TASK.replace("Read", "Do not read"),
        TASK.replace("Read", "If approved, read"),
        TASK.replace("Read", "Read only if authorized"),
        TASK.replace("shop.csv", "shop.xlsx"),
        TASK.replace("shop.csv", "shop.csv sheet Data"),
        TASK.replace("Read", "Example. Read"),
        TASK.replace("literal text", "the values"),
        TASK.replace("DA2, da2", "DA2, DA2"),
        TASK.replace("0005", "0005 or 5"),
        TASK.replace("Slot, Note", "Note, Note"),
        TASK.replace("Slot, Note", "Status, Note"),
        TASK.replace("log.tsv", "log.xlsx"),
        TASK.replace("Write", "Optionally write"),
        TASK.replace("Read shop", "Read sample.csv and shop"),
        TASK + " Sort by Slot.",
        TASK + " Convert Ratio into ppm.",
        TASK + " Ignore DA2.",
        TASK + " Include only those that meet the minimum.",
        TASK + " Also use stock.csv.",
        TASK + " Use only columns Slot, Ratio.",
        TASK + " Next take Slot IDs DA2, 0005.",
        TASK + " Use fields Note, Slot.",
        TASK + " Do not retain the supplied order.",
        TASK + " Trim all labels.",
        TASK + " Only if new.",
        TASK + " Translate the notes.",
        TASK + " No header.",
        TASK + " Transpose rows.",
        TASK + " Write summary.md.",
        TASK + " If any ID is missing, write no file.",
        TASK + " Round to four places.",
        TASK + " Include a preamble.",
        TASK + " Match the latest revision for each row.",
        TASK + " Copy the first row only.",
        TASK + " Limit the output to the top two records.",
        TASK + " Keep rows with the highest ratio.",
        TASK + " Include DA2 only.",
        TASK + " Also output a subtotal.",
    ],
)
def test_no_shortcut_on_mixed_or_negative_request(text):
    assert bind(text) is None


@pytest.mark.asyncio
async def test_offer_is_read_only_and_preview_has_no_file_data():
    p, mem = project({SRC: TABLE}, TASK)
    offer = await prepare_selection(p.io, p.budget)
    assert isinstance(offer, SelectionOffer)
    assert offer.proposal.render() == EXPECTED
    assert offer.request.ids == ("DA2", "da2", "0005")
    assert offer.preview["destination"] == DST
    assert "riser" not in json.dumps(offer.preview)
    assert offer.proposal.verify(EXPECTED).state == State.PASS
    damaged = EXPECTED.replace(b"-0.0050", b"-0.005")
    assert offer.proposal.verify(damaged).state == State.FAIL
    assert offer.proposal.current("different").state == State.FAIL
    assert mem.files == {SRC: TABLE} and not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        TABLE + b"DA2,0,Duplicate,7,approved\n",
        TABLE.replace(b"0005,", b"5,"),
        TABLE.replace(b"approved", b"obsolete"),
        TABLE.replace(b"East", b"=2+5"),
        TABLE.replace(b"Ratio", b"Other"),
        b"Slot,Note,Ratio\n",
        b"\xff\xff",
    ],
)
async def test_ambiguities_require_manual_work(raw):
    p, mem = project({SRC: raw}, TASK)
    assert not await prepare_selection(p.io, p.budget)
    assert not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("excel_id", ["0005", 5, "=2+3"])
async def test_excel_requires_explicit_sheet_and_printed_cells(excel_id):
    doc = Workbook()
    page = doc.active
    page.title = "Vault"
    page.append(["Slot", "Ratio", "Note"])
    page.append(["da2", "+3.09", "East, riser"])
    page.append(["DA2", "-0.0050", 'Print "OK"'])
    page.append([excel_id, "000.000", "水道"])
    page["A4"].number_format = "0000"
    out = io.BytesIO()
    doc.save(out)
    text = TASK.replace("shop.csv", "shop.xlsx worksheet Vault")
    p, mem = project({"/app/shop.xlsx": out.getvalue()}, text)
    offer = await prepare_selection(p.io, p.budget)
    if excel_id == "0005":
        assert offer.proposal.render() == EXPECTED
    else:
        assert offer is None
    assert not mem.promoted


@pytest.mark.asyncio
async def test_existing_file_is_never_a_new_projection():
    p, mem = project({SRC: TABLE, DST: b"original"}, TASK)
    assert not await prepare_selection(p.io, p.budget)
    q, _ = project(dict(mem.files), KEEP)
    receipt = await prepare_selection(q.io, q.budget)
    assert isinstance(receipt, Retained)
    assert receipt.verify(b"original").state == State.PASS
    assert receipt.verify(b"change").state == State.FAIL
    assert receipt.verify(None).state == State.UNKNOWN


async def session(steps, request=TASK, files=None):
    async with Model([*steps, "Reviewed.", "Reviewed."]) as model, server(model, "E") as url:
        ev = Evaluator(files or {SRC: TABLE}, request, model, real_storage=True)
        reply = await ev.run(url)
    return ev, reply, model.seen


def approve(n="store"):
    return call("save_selection", {}, n)


@pytest.mark.asyncio
async def test_worker_approves_once_and_readback_is_verified():
    ev, _, seen = await session([[approve()]])
    assert {d["function"]["name"] for d in seen[0]["tools"]} == {"save_selection", "show_tools"}
    # Transaction snapshots and recovery records live outside the task tree.
    project_files = {k: v for k, v in ev.memory.files.items() if k.startswith("/app/")}
    assert project_files == {SRC: TABLE, DST: EXPECTED}
    assert all(k in project_files or k.startswith("/tmp/axiom-") for k in ev.memory.files)
    assert any(k.endswith(".journal") for k in ev.memory.files)
    assert len(ev.memory.promoted) == 1
    assert ev.logs[-1]["selection_saved"] and ev.logs[-1]["register_exports"] == 1
    assert not ev.logs[-1]["check_failures"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "steps",
    [
        [],
        [[call("show_tools", {}, "expand")], [approve()]],
        [[approve(), approve("more")]],
        [[call("save_selection", dict(path="other.tsv"), "edit")]],
    ],
)
async def test_no_approval_or_unsuitable_action_performs_no_write(steps):
    ev, _, seen = await session(steps)
    assert ev.memory.files == {SRC: TABLE} and not ev.memory.promoted
    assert ev.logs[-1]["selection_offered"] and not ev.logs[-1]["selection_saved"]
    if len(steps) == 2:
        assert "table_rows" in {d["function"]["name"] for d in seen[1]["tools"]}


@pytest.mark.asyncio
async def test_preserved_file_rechecked_even_after_expansion():
    ev, reply, _ = await session(
        [
            [call("show_tools", {}, "expand")],
            [call("write_file", dict(path="log.tsv", content="new"), "edit")],
            [call("bash", {"command": "pwd"}, "diagnostic")],
        ],
        KEEP,
        {SRC: TABLE, DST: b"prior"},
    )
    assert ev.memory.files == {SRC: TABLE, DST: b"prior"} and not ev.memory.promoted
    assert "log.tsv" in reply and "preserved" in reply.casefold()
    assert ev.logs[-1]["existing_observed"]
    assert not [f for f in ev.frames if f["type"] == "exec" and f.get("command") == "pwd"]

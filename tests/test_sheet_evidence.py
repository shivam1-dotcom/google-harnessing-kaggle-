"""Match physical sheet coordinates to the measurements behind a claim."""

from io import BytesIO

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.registers import discover
from axiom.checks.sources import read_series, resolve
from tests.memory import project
from tests.test_registers import REVISION, source_file

FROM = "/app/line.xlsx"


def book(rows, hidden, *, offset=0):
    doc = openpyxl.Workbook()
    doc.active.title = "Other"
    doc.active.column_dimensions["B"].hidden = True
    tab = doc.create_sheet("Log")
    for _ in range(offset):
        tab.append([])
    for row in rows:
        tab.append(row)
    if hidden == "grouped":
        tab.column_dimensions.group("C", "F", hidden=True)
    elif hidden == "default":
        tab.sheet_format.zeroHeight = True
    elif isinstance(hidden, int):
        tab.row_dimensions[hidden + offset].hidden = True
    elif hidden:
        tab.column_dimensions[hidden].hidden = True
    raw = BytesIO()
    doc.save(raw)
    doc.close()
    return raw.getvalue()


@pytest.mark.parametrize("route", ["named", "cell", "across"])
@pytest.mark.parametrize(
    "hidden", [1, 2, 4, "A", "B", "C", "D", "E", "F", "G", "H", "grouped", "default", None, 3, "I"]
)
def test_full_revision_history_and_identity_must_be_visible(hidden, route):
    data = [
        ["Asset ID", "Load", "Unit", "Revision", "Supersedes", "Status", "Lineage", "Frame", "Notes"],
        ["G4", 40, "N", "D0", "", "approved", "d1", "shop", "date"],
        ["G42", 2, "kN", "B", "", "approved", "b1", "lab", "date"],
        ["G4", 43, "N", "D1", "D0", "approved", "d2", "shop", "date"],
    ]
    offset = 0 if route == "across" else 3
    raw = book(data, hidden, offset=offset)
    common = dict(path=FROM, field="Load", sheet="Log")
    named = {**common, "header_row": 1 + offset, "match": {"Asset ID": "G4"}}
    address = {**common, "cell": f"B{4 + offset}", "unit_cell": f"C{4 + offset}"}
    cache = {}

    def check(blob):
        if route == "across":
            readings = discover(blob, FROM, dict(field="Load", match={"asset_id": "G4"}), cache=cache)
        else:
            readings = read_series(blob, named if route == "named" else address, cache=cache)
        return resolve(readings, "N")

    clean = book(data, None, offset=offset)
    assert check(clean).value == 43
    for _ in range(2):
        if hidden in (None, 3, "I"):
            assert check(raw).value == 43
        else:
            with pytest.raises(ValueError, match="conceal"):
                check(raw)
    assert check(clean).value == 43


@pytest.mark.parametrize("column", ["A", "B", "C", "D", None])
def test_sparse_address_and_anonymous_record_follow_the_physical_column(column):
    raw = book(
        [[None, "Pressure", None, "Unit"], [None, 1, None, "kPa"], [None, 3, None, "kPa"]], column
    )
    loc = dict(path=FROM, sheet="Log", field="Pressure", cell="B3", unit_cell="D3")
    if column in ("B", "D"):
        with pytest.raises(ValueError, match="conceal"):
            read_series(raw, loc)
    else:
        assert resolve(read_series(raw, loc), "Pa").value == 3000


@pytest.mark.parametrize("position", ["C", 2, None])
@pytest.mark.asyncio
async def test_hidden_governing_register_cannot_authorize_replacing_a_consistent_project(position):
    file = book([list(REVISION), list(REVISION.values())], position)
    files, message, draft = source_file(file, "spans.xlsx")
    worker, session = project(files, message, "E")
    result = await worker.run(**draft)
    if position:
        assert result["unresolved"] and not worker.repairs
        assert b"48 kN" in session.files["/app/memo.md"]
    else:
        assert worker.repairs and b"52 kN" in session.files["/app/memo.md"]
    assert session.files["/app/spans.xlsx"] == file


@pytest.mark.parametrize("where", ["value", "unit", "elsewhere", "valid"])
@pytest.mark.asyncio
async def test_saved_claim_cannot_hide_the_displayed_value_or_unit(where):
    rows = [["note", None, None], [None, 42, None], [None, None, "m"]]
    hidden = {"value": 2, "unit": "C", "elsewhere": 1, "valid": None}[where]
    data = {"/app/from.txt": b"Length: 21 m\n", FROM: book(rows, hidden)}
    ctx, store = project(dict(data), "Read from.txt. Write line.xlsx.", "E")
    report = await audit_claim(
        ctx.io,
        [dict(key="x", unit="m", sources=[dict(path="from.txt", field="Length")])],
        "x*2",
        dict(path=FROM, sheet="Log", cell="B2", unit_cell="C3", field="Length"),
        "m",
    )
    assert report.check.state == (State.UNKNOWN if where in {"value", "unit"} else State.PASS)
    assert store.files == data and not store.promoted

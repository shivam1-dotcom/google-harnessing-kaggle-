"""Physical authority must not depend on how a user spelled a spreadsheet locator."""

import io
from decimal import Decimal

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.sources import read_primary, resolve
from tests.memory import project

HEADER = ["asset", "Length", "Unit", "Status", "Revision", "Supersedes", "Frame"]
BASE = ["R08", 30, "m", "approved", "A", "", ""]


def sheet(rows):
    b = openpyxl.Workbook()
    b.active.title = "Log"
    for row in rows:
        b.active.append(row)
    dst = io.BytesIO()
    b.save(dst)
    b.close()
    return dst.getvalue()


def addr(row=2, **args):
    return dict(
        {
            "path": "/app/table.xlsx",
            "sheet": "Log",
            "field": "Length",
            "cell": f"B{row}",
            "unit_cell": f"C{row}",
        },
        **args,
    )


@pytest.mark.parametrize("line", [2, 3, 4])
def test_entity_and_real_issue_are_preserved_and_not_inferred_from_position(line):
    header = HEADER + ["lineage"]
    first = BASE + ["scan-A"]
    last = ["R08", 32500, "mm", "approved", "B", "A", "", "scan-B"]
    other = ["R04", 1000, "mm", "approved", "M", "", "", "log"]
    rows = [first, other]
    rows.insert(line - 2, last)
    raw = sheet([header, *rows])
    cache = {}
    for _ in range(2):
        obs = read_primary(raw, addr(line), cache=cache)
        assert obs.field == "length" and obs.entity == (("asset", "R08"),)
        assert obs.source.lineage == "scan-B" and obs.source.revision == "B"
        assert obs.source.supersedes == "A" and obs.source.status == "approved"
        assert resolve([obs], "m").value == Decimal("32.5")
        assert f"B{line}" in obs.source.locator and f"C{line}" in obs.source.locator
        assert read_primary(raw, addr(rows.index(other) + 2), cache=cache).source.lineage == "log"
        with pytest.raises(ValueError):
            read_primary(raw, addr(rows.index(first) + 2), cache=cache)


@pytest.mark.parametrize(
    "kind",
    [
        "wrong-field",
        "wrong-caption",
        "units",
        "shifted",
        "double",
        "empty",
        "blank-issue",
        "same-issue",
        "case",
        "alias",
        "unlinked",
        "frame",
        "self",
        "id",
        "metadata",
        "unit-field",
        "orphan",
        "retracted",
        "extra-field",
    ],
)
def test_different_context_cannot_be_hidden_by_addressing(kind):
    names = HEADER.copy()
    selected = BASE.copy()
    peer = ["R77", 9, "m", "approved", "B", "", ""]
    loc = addr()
    if kind == "wrong-field":
        loc["field"] = "Thickness"
    if kind == "wrong-caption":
        loc["field"] = "Length [mm]"
    if kind == "units":
        names[1] = "Length (mm)"
    if kind == "shifted":
        loc["unit_cell"] = "C3"
    if kind == "double":
        names.append("Length")
        selected.append(5)
    if kind == "empty":
        selected[0] = ""
    if kind in {"blank-issue", "same-issue", "unlinked", "case"}:
        peer[0] = "R08"
        if kind == "blank-issue":
            peer[4] = None
        if kind == "same-issue":
            peer[4] = "A"
        if kind == "case":
            peer[1], peer[2], peer[4] = 30, "m", "A"
    if kind == "alias":
        names.append("Asset")
        selected.append("R41")
    if kind == "frame":
        selected[6] = "?"
    if kind == "self":
        selected[5] = "A"
    if kind == "id":
        selected[0] = 1.2
    if kind == "metadata":
        names.append("STATUS")
        selected.append("obsolete")
    if kind == "unit-field":
        names.append("reported units")
        selected.append("mm")
        loc["unit_cell"] = "H2"
    if kind == "orphan":
        selected[4], selected[5] = "", "P0"
    if kind == "retracted":
        selected[3] = "withdrawn"
    if kind == "extra-field":
        names.append("Length [m]")
        selected.append(3)
    original = sheet([names, selected, peer])
    cache = {}
    for _ in range(2):
        try:
            r = read_primary(original, loc, cache=cache)
        except ValueError:
            continue
        assert resolve([r], "m").state == State.UNKNOWN


@pytest.mark.parametrize(
    "values,cell,unit_cell",
    [
        ([[3, "m"]], "A1", "B1"),
        ([["Rate"], [3], ["m"]], "a2", "A3"),
        ([["Measured"], ["Unit", "m"], ["Length", 3]], "b3", "B2"),
        ([["Title"], [], ["Length [m]", "Unit"], [3, "m"]], "A4", "B4"),
        ([[None, "Length", "Unit", None], [None, 3, "m", None]], "B2", "C2"),
    ],
)
def test_exact_free_coordinates_and_table_titles_are_supported(values, cell, unit_cell):
    r = read_primary(sheet(values), addr(cell=cell, unit_cell=unit_cell))
    assert r.value == 3 and r.unit == "m" and not r.entity


@pytest.mark.parametrize(
    "mode", ["direct", "other", "successor", "ambiguous", "obsolete", "related", "manual"]
)
@pytest.mark.parametrize("caption", ["Length", "LENGTH"])
@pytest.mark.asyncio
async def test_precise_cell_does_not_move_to_another_issue_in_named_files(mode, caption):
    second = "R40" if mode == "other" else "R08"
    status = "superseded" if mode == "obsolete" else "approved"
    previous = "" if mode == "ambiguous" else "A"
    extra = f"asset,{caption},unit,revision,status,supersedes\n{second},34,m,B,{status},{previous}\n".encode()
    raw = sheet([HEADER, BASE])
    both = {"/app/table.xlsx": raw, "/app/source.csv": extra, "/app/report.txt": b"Result: 60 m\n"}
    named = "table.xlsx" if mode == "direct" else "table.xlsx and source.csv"
    p, m = project(both, f"Read {named}. Write report.txt.", "E")
    locs = [addr()]
    if mode == "manual":
        locs = [dict(path="table.xlsx", sheet="Log", field="Length", match={"asset": "R08"})]
    if mode == "related":
        locs.append(dict(path="source.csv", field=caption, match={"asset": "R08"}))
    result = await audit_claim(
        p.io,
        [dict(key="s", unit="m", sources=locs)],
        "s*2",
        dict(path="report.txt", field="Result"),
        "m",
    )
    if mode in {"direct", "other", "obsolete"}:
        assert result.check.state == State.PASS
    elif mode in {"related", "manual"}:
        assert result.check.state == State.FAIL and result.check.expected.startswith("68")
    else:
        assert result.check.state == State.UNKNOWN
    assert m.files == both and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["draft", "obsolete", "void", "preliminary", "for review", "approved", "final", "", "maybe"]
)
async def test_an_issue_header_on_a_saved_claim_is_not_ignored(mode):
    status = f"Status: {mode}\n" if mode else ""
    data = {
        "/app/feed.txt": b"Input: 5 m\n",
        "/app/report.txt": f"Revision: B\n{status}Result: 10 m\n".encode(),
    }
    p, m = project(data, "Read feed.txt. Write report.txt.", "E")
    c = await audit_claim(
        p.io,
        [dict(key="x", unit="m", sources=[dict(path="feed.txt", field="Input")])],
        "x*2",
        dict(path="report.txt", field="Result"),
        "m",
    )
    assert c.check.state == (State.PASS if mode in {"approved", "final", ""} else State.UNKNOWN)
    assert m.files == data and not m.promoted


@pytest.mark.asyncio
async def test_cell_and_saved_field_with_same_printed_lineage_are_not_independent():
    rows = [HEADER + ["Lineage"], BASE + ["copy-of-input"]]
    data = {
        "/app/table.xlsx": sheet(rows),
        "/app/result.txt": b"Lineage: copy-of-input\nResult: 60 m\n",
    }
    p, m = project(data, "Read table.xlsx. Write result.txt.", "E")
    r = await audit_claim(
        p.io,
        [dict(key="x", unit="m", sources=[addr()])],
        "x*2",
        dict(path="result.txt", field="Result"),
        "m",
    )
    assert r.check.state == State.UNKNOWN and not m.promoted

"""Material location constraints apply to independent reads and graph repair alike."""

import io
import json
from itertools import product

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.sources import read_primary
from axiom.tools import TOOLS
from harness import arguments
from tests.fixtures import beam
from tests.memory import project

ROW = b"Tag,Span (m),Unit,Length UOM\nJ,3,m,m\n"
HEADER = dict(path="record.csv", field="Span (m)", match={"Tag": "J"})
DOC = b"Tag: J\nspan: 3 m\n"


@pytest.mark.parametrize(
    "bad",
    [
        {"sheet": "Log"},
        {"page": 1},
        {"unit_cell": "B2"},
        {"cell": "C3"},
        {"json_path": []},
        {"header_row": 1.1},
        {"header_row": True},
        {"header_row": "1"},
        {"header_row": 0},
        {"header_row": -1},
        {"field": 3},
        {"unit_field": ""},
        {"unit_field": "Unprinted"},
        {"unit_field": None},
    ],
)
def test_never_return_a_number_for_an_ignored_locating_term(bad):
    cache = {}
    for _ in range(2):
        assert read_primary(ROW, HEADER, cache=cache).value == 3
        with pytest.raises(ValueError):
            read_primary(ROW, {**HEADER, **bad}, cache=cache)


@pytest.mark.parametrize(
    "extra",
    [
        dict(sheet="Book"),
        dict(header_row=1),
        dict(unit_field="m"),
        dict(unit_cell="A1"),
        dict(json_path=[]),
        dict(page=1),
    ],
)
def test_unpaginated_labels_do_not_offer_numbered_pages_or_table_coordinates(extra):
    loc = dict(path="wall.txt", field="span", match={"Tag": "J"})
    assert read_primary(DOC, loc).value == 3
    with pytest.raises(ValueError):
        read_primary(DOC, {**loc, **extra})


@pytest.mark.parametrize("label,expected", [("cm", False), ("m", True), ("mm", False), ("", False)])
def test_declared_column_heading_and_primary_unit_must_all_agree(label, expected):
    loc = {**HEADER, "unit_field": "Length UOM"}
    blob = ROW.replace(b",3,m,m", b",3,m," + label.encode())
    if expected:
        assert read_primary(blob, loc).unit == "m"
    else:
        with pytest.raises(ValueError):
            read_primary(blob, loc)
    with pytest.raises(ValueError):
        read_primary(ROW.replace(b"3,m,m", b"3,cm,m"), loc)
    with pytest.raises(ValueError):
        read_primary(ROW.replace(b"3,m,m", b"3,cm,m"), HEADER)


@pytest.mark.parametrize(
    "path,expected",
    [
        (["01"], "3"),
        (["1"], "9"),
        (["items", "1"], "3"),
        (["items", 1], "3"),
        (["items", 0], "1"),
        (["items", -1], None),
        (["items", "-1"], None),
        (["items", "01"], None),
        (["items", "1.0"], None),
        (["items", True], None),
        (["items", 1.0], None),
        (["items", 2], None),
        ([1], None),
        (["items", ""], None),
    ],
)
def test_numeric_object_keys_and_array_indexes_are_contextual_even_with_warm_cache(path, expected):
    def r(n):
        return {"value": n, "unit": "m"}

    data = json.dumps({"1": r(9), "01": r(3), "items": [r(1), r(3)]}).encode()
    cache = {}
    read_primary(data, dict(path="asset.json", json_path=["items", 1]), cache=cache)
    loc = dict(path="asset.json", json_path=path)
    if expected:
        assert str(read_primary(data, loc, cache=cache).value) == expected
    else:
        with pytest.raises(ValueError):
            read_primary(data, loc, cache=cache)


def worksheet(hidden):
    b = openpyxl.Workbook()
    b.active.title = "Other"
    s = b.create_sheet("Log")
    s.append(["Tag", "Span", "Unit"])
    s.append(["J", 3, "m"])
    s.sheet_state = hidden
    blob = io.BytesIO()
    b.save(blob)
    b.close()
    return blob.getvalue()


@pytest.mark.parametrize("hidden", ["visible", "hidden", "veryHidden"])
@pytest.mark.parametrize("cell", [True, False])
def test_only_visible_sheets_with_unambiguous_locators_can_be_conclusive(hidden, cell):
    raw = worksheet(hidden)
    base = dict(path="r.xlsx", sheet="Log", field="Span")
    loc = dict(base, cell="B2", unit_cell="C2") if cell else dict(base, match={"Tag": "J"})
    cache = {}
    if hidden == "visible":
        assert read_primary(raw, loc, cache=cache).value == 3
    else:
        with pytest.raises(ValueError):
            read_primary(raw, loc, cache=cache)
    for edit in (
        {"cell": "B2", "header_row": 1},
        {"unit_cell": "C2", "match": {"Tag": "J"}},
        {"json_path": []},
        {"cell": "C2", "unit_cell": "C2"},
        {"unit_cell": "C2", "cell": "b02"},
    ):
        with pytest.raises(ValueError):
            read_primary(raw, {**loc, **edit}, cache=cache)


@pytest.mark.parametrize("mode", ["ok", "invalid-input", "invalid-output", "wrong-number"])
@pytest.mark.asyncio
async def test_actual_tool_schema_can_reach_a_nested_array_and_reject_bad_qualifiers(mode):
    data = b'{"loads":[{"force":7,"unit":"kN"},{"force":15,"unit":"kN"}]}'
    answer = b"force: 16 kN\n" if mode == "wrong-number" else b"force: 15 kN\n"
    obj, _ = project(
        {"/app/loads.json": data, "/app/result.md": answer}, "Read loads.json. Write result.md."
    )
    target = {"path": "result.md", "field": "force"}
    request = {"path": "loads.json", "field": "force", "json_path": ["loads", "1"]}
    if mode == "invalid-input":
        request["header_row"] = 1
    elif mode == "invalid-output":
        target["page"] = 2
    raw = dict(
        inputs=[dict(key="load", unit="N", sources=[request])],
        formula="load",
        output=target,
        unit_label="kN",
    )
    args = arguments(dict(name="verify_claim", arguments=json.dumps(raw)), TOOLS)
    audit = await audit_claim(obj.io, **args)
    assert audit.check.state == {"ok": State.PASS, "wrong-number": State.FAIL}.get(mode, State.UNKNOWN)


@pytest.mark.parametrize(
    ("policy", "extra"),
    list(
        product(
            ["C", "D", "E"],
            [{}, {"sheet": "absent"}, {"page": 2}, {"cell": "A9"}, {"unit_field": "other"}],
        )
    ),
)
@pytest.mark.asyncio
async def test_bad_reference_stops_a_repair_even_when_the_number_looks_right(policy, extra):
    files, text, plan = beam()
    plan["inputs"][0]["sources"][1].update(extra)
    obj, mem = project(dict(files), text, policy)
    result = await obj.run(**plan)
    assert bool(result["unresolved"]) == bool(extra)
    assert result["repairs"] == int(not extra)
    if extra:
        assert b"48 kN" in mem.files["/app/memo.md"]
    else:
        assert b"52 kN" in mem.files["/app/memo.md"]
    assert all(mem.files[k] == data for k, data in files.items())

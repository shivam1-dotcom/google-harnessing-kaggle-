"""Explicitly wrong selectors must be no more authoritative than guesses."""

import json
from itertools import permutations

import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.sources import read_primary, resolve
from tests.fixtures import beam
from tests.memory import project


def observed(revision, value, parent="", status="approved", asset="P1", field="width", unit="m"):
    row = dict(key=asset, unit=unit, revision=revision, status=status, supersedes=parent)
    row[field] = value
    return read_primary(
        json.dumps(row).encode(), dict(path=revision + ".json", field=field, match={"key": asset})
    )


@pytest.mark.parametrize(
    "asset,field", [("P2", "width"), ("P1", "length"), ("p1", "width"), ("P01", "width")]
)
def test_same_revision_name_cannot_switch_an_asset_or_dimension(asset, field):
    first = observed("A", 9)
    other = observed("B", 11, "A", asset=asset, field=field)
    for pair in permutations((first, other)):
        result = resolve(pair, "m")
        assert result.state == State.UNKNOWN and "selector" in result.reason and not result.proven


def test_numerically_equivalent_label_change_preserves_primary_identity():
    a = observed("P", 5)
    b = observed("Q", 5100, "P", field="Width [mm]", unit="mm")
    assert resolve([a, b], "mm").value == 5100


def test_document_qualifiers_are_not_units():
    a = read_primary(
        b"width (east): 5 m\nrevision: A\nstatus: approved", {"path": "A.txt", "field": "width (east)"}
    )
    b = read_primary(
        b"width (west): 6 m\nrevision: B\nstatus: approved\nsupersedes: A",
        {"path": "B.txt", "field": "width (west)"},
    )
    assert resolve([a, b], "m").state == State.UNKNOWN


@pytest.mark.parametrize("invalid", ["", " ", False, None, [], {}])
def test_empty_or_composite_selector_cannot_match_a_unique_row(invalid):
    row = {"id": invalid, "value": 17, "unit": "A"}
    with pytest.raises(ValueError, match="selector"):
        read_primary(json.dumps(row).encode(), {"path": "A.json", "match": {"id": invalid}})


@pytest.mark.parametrize(
    "middle,accepted",
    [("superseded", True), ("replaced", True), ("draft", False), ("withdrawn", False), ("void", False)],
)
def test_cannot_shortcut_a_revision_chain(middle, accepted):
    chain = [observed("C", 7), observed("D", 8, "C", middle), observed("A", 9, "D")]
    for order in permutations(chain):
        result = resolve(order, "m")
        assert (result.value == 9) if accepted else (result.state == State.UNKNOWN)


def test_cycle_between_earlier_issues_cannot_justify_a_repair():
    first = observed("A", 5, "B", "superseded")
    middle = observed("B", 6, "A", "superseded")
    last = observed("C", 7, "B")
    assert "circular" in resolve([first, middle, last], "m").reason


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["without_filter", "different_id"])
async def test_mixed_asset_neither_rewrites_outputs_nor_certifies_independent_claim(mode):
    files, text, plan = beam()
    files["/app/a.csv"] = files["/app/a.csv"].replace(b"bay", b"elsewhere")
    locs = plan["inputs"][0]["sources"]
    if mode == "without_filter":
        locs[1].pop("match")
    else:
        locs[1]["match"] = {"id": "elsewhere"}
    files["/app/claim.txt"] = b"result: 6.5 m\n"
    obj, mem = project(files, text, "E")
    review = await audit_claim(
        obj.io,
        inputs=[dict(key="s", unit="m", sources=locs)],
        formula="s",
        output={"path": "claim.txt", "field": "result"},
        unit_label="m",
    )
    assert review.check.state == State.UNKNOWN
    result = await obj.run(**plan)
    assert result["unresolved"] and not result["repairs"]
    assert b"48 kN" in mem.files["/app/memo.md"]


@pytest.mark.asyncio
async def test_missing_middle_can_only_connect_explicitly_linked_rows():
    f, text, plan = beam()
    terminal = f["/app/a.csv"].replace(b"R2,approved,R1", b"R3,approved,R2")
    f["/app/a.csv"] = f["/app/a.csv"].replace(b"approved", b"superseded")
    f["/app/final.csv"] = terminal.replace(b"6500", b"7000")
    plan["inputs"][0]["sources"].pop()
    obj, env = project(f, "Read final.csv. " + text, "E")
    result = await obj.run(**plan)
    assert result["repairs"] == 1 and not result["unresolved"]
    assert len(obj.evidence["L"]) == 3 and b"56 kN" in env.files["/app/memo.md"]

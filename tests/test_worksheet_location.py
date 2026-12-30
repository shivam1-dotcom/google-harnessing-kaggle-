"""Literal location is distinct from a workbook's default tab."""

import json
from dataclasses import replace
from io import BytesIO

import openpyxl
import pytest

from axiom.evidence import Source
from axiom.fields import field_offer
from axiom.locations import build, request
from axiom.requirements import Contracts

SRC = "/app/stores.xlsx"
BASE = "Read stores.xlsx {selector}. For component GP09, write the Area code to part.txt."


def workbook(damage=""):
    b = openpyxl.Workbook()
    b.active.append(["Area", "Component"])
    b.active.append(["WRONG", "GP09"])
    ws = b.create_sheet("Release 3")
    ws.append(["Area", "Component"])
    ws.append(["071", "GP091"])
    ws.append(["09-Ω", "GP09"])
    if damage == "hidden":
        ws.row_dimensions[3].hidden = True
    if damage == "column":
        ws.column_dimensions["B"].hidden = True
    if damage == "formula":
        ws["A3"] = '="A"'
    if damage == "invisible":
        ws.sheet_state = "hidden"
    if damage == "alias":
        ws["A3"], ws["B3"] = "GP09", "not-it"
    if damage == "ambiguous":
        ws["C1"] = "Area code"
        ws["C2"] = "ZZ"
        ws["C3"] = "??"
    f = BytesIO()
    b.save(f)
    b.close()
    return f.getvalue()


def locate(selector, damage=""):
    c = Contracts.parse(BASE.format(selector=selector), "/app")
    q = request(c)
    assert q is not None
    return c, build(c, q, {SRC: workbook(damage)})


@pytest.mark.parametrize(
    "selector",
    [
        "sheet Release 3",
        'worksheet "Release 3"',
        "on worksheet 'Release 3'",
        "IN SHEET Release 3",
        ", worksheet Release 3",
        "from sheet Release 3",
    ],
)
def test_select_named_worksheet_and_rebind_evidence(selector):
    c, loc = locate(selector)
    proof = field_offer(c, loc, str)
    assert proof and proof.render() == "09-Ω\n".encode() and proof.literal_request(c, loc)
    assert all(
        "sheet Release 3" in n.locator for n in proof.graph.nodes.values() if isinstance(n, Source)
    )
    assert not proof.verify(b"WRONG").state == "PASS"
    body = json.loads(loc.packet)
    body["sources"][0]["sheet"] = "Sheet"
    other = replace(loc, packet=json.dumps(body))
    assert not proof.literal_request(c, other)
    assert field_offer(c, other, str) is None


@pytest.mark.parametrize("damage", ["hidden", "column", "invisible", "formula"])
def test_no_concealed_or_computed_observations(damage):
    with pytest.raises(ValueError):
        locate("on worksheet Release 3", damage)


@pytest.mark.parametrize("damage", ["alias", "ambiguous"])
def test_no_assigned_value_from_another_field(damage):
    c, loc = locate("worksheet Release 3", damage)
    assert field_offer(c, loc, str) is None


@pytest.mark.parametrize(
    "selector",
    [
        "on worksheet Release 3, sheet Sheet",
        "on sheet Sheet, worksheet Release 3",
        "after permission on worksheet Release 3",
        "if approved on worksheet Release 3",
        "using the default worksheet",
        "between tabs",
    ],
)
def test_reject_unclear_or_conditional_source(selector):
    assert request(Contracts.parse(BASE.format(selector=selector), "/app")) is None


def test_no_guess_from_incomplete_grammar():
    c, loc = locate("with a summary attached on worksheet Release 3")
    assert field_offer(c, loc, str) is None

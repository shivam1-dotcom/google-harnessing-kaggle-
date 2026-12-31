"""Reopened values must retain their type, precision and sign."""

from decimal import Decimal
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

import openpyxl
import pytest

from axiom import render, worksheet
from axiom.checks import State
from axiom.checks.files import inspect_file
from axiom.checks.sources import Formula
from axiom.evidence import number, within
from axiom.project import complete
from tests.memory import project


@pytest.mark.parametrize(
    "first,second,valid",
    [
        ("true", "1", False),
        ("0.0", "false", False),
        ("1", "1.0", True),
        ("0.01", "1e-2", True),
        ("1", "1.00000000000000001", False),
        ("1e-500", "0", False),
        ("9e500", "8e500", False),
        ('{"v":1,"w":[1,null]}', '{"w":[1,null],"v":1}', True),
        ('{"v":true,"v":true}', '{"v":true}', False),
        ('"7"', "7", False),
        ("[1,2]", "[2,1]", False),
    ],
)
def test_nested_json_uses_the_json_number_and_boolean_types(first, second, valid):
    def nested(x):
        return '{"result":[{"head":' + x + "}]}"

    tested = inspect_file("r.json", nested(second).encode(), expected_text=nested(first))
    assert complete(tested) == valid


@pytest.mark.parametrize("suffix,delimiter", [("csv", ","), ("tsv", "\t")])
@pytest.mark.parametrize(
    "spelling,correct",
    [("2e-50", True), ("20e-51", True), ("0", False), ("-2e-50", False), ("2e-51", False)],
)
def test_small_delimited_measurements(suffix, delimiter, spelling, correct):
    raw = f"label{delimiter}mass\nV{delimiter}{spelling}\n".encode()
    assert (
        complete(inspect_file("r." + suffix, raw, expected_rows=[["label", "mass"], ["V", 2e-50]]))
        == correct
    )


def book(x, literal=False):
    wb = openpyxl.Workbook()
    try:
        ws = wb.active
        ws.append(["value"])
        ws.append([x])
        if literal:
            ws["A2"].data_type = "s"
        b = BytesIO()
        wb.save(b)
        return b.getvalue()
    finally:
        wb.close()


@pytest.mark.parametrize(
    "expected,actual,ok",
    [
        ("07", "07", True),
        ("7", 7, False),
        (7, "7", False),
        (2.2e-25, 2.2e-25, True),
        (0, 1.1e-24, False),
        (-4e-40, 4e-40, False),
        (1.0000000000000002, 1.0000000000000002, True),
        (1, True, False),
        (2.5, 2.50000000000001, False),
    ],
)
def test_excel_preserves_cell_semantics(expected, actual, ok):
    assert complete(inspect_file("s.xlsx", book(actual), expected_rows=[["value"], [expected]])) == ok


@pytest.mark.parametrize("as_text", [False, True])
def test_literal_spreadsheet_expression_does_not_calc(as_text):
    checks = inspect_file("r.xlsx", book("=2+3", as_text), expected_rows=[["value"], [Formula("=2+3")]])
    assert complete(checks) is not as_text


def test_comparison_is_exact_at_the_last_place_and_derived_tolerances_are_bounded():
    assert not within(Decimal("1.000000000000000000000000000000001"), Decimal(0), Decimal(1))
    assert within(Decimal(1), Decimal(0), Decimal(1))
    assert worksheet.tolerance(Decimal("1e-90")) == Decimal("1e-102")
    assert worksheet.tolerance(Decimal(0)) == 0
    with pytest.raises(ValueError):
        number("1e-91")


@pytest.mark.parametrize("x,forged", [("0", "1e-85"), ("2e-87", "0"), ("-1e-90", "2e-90")])
def test_zero_or_opposite_cache_fails_even_if_the_expression_is_intact(x, forged):
    obj, _ = project({}, "Write tab.xlsx with input and result.", "E")
    obj.plan(
        inputs=[dict(key="x", value=x, unit="A")],
        calculations=[dict(key="y", expression="2*x", unit="A")],
        outputs=[
            dict(path="tab.xlsx", sheet="Notes", rows=[["input", "result"], ["{{x}}", "{{y:formula}}"]])
        ],
    )
    spec = obj.specs["/app/tab.xlsx"]
    raw = render.render(spec, obj.facts)
    assert complete(render.verify(spec, raw, obj.facts))
    dst = BytesIO()
    with ZipFile(BytesIO(raw)) as src, ZipFile(dst, "w") as out:
        for member in src.namelist():
            data = src.read(member)
            if member == "xl/worksheets/sheet1.xml":
                root = ElementTree.fromstring(data)
                cell = root.find(".//{*}c[@r='B2']")
                assert cell.find("{*}f").text
                cell.find("{*}v").text = forged
                data = ElementTree.tostring(root)
            out.writestr(member, data)
    checked = render.verify(spec, dst.getvalue(), obj.facts)
    assert any(r.state == State.FAIL and r.key.endswith("/cached") for r in checked)
    # The independent calculation remains intact. The saved formula check
    # also covers its displayed value, so it must withhold approval.
    previous = next(r for r in render.verify(spec, raw, obj.facts) if "/formula/" in r.key)
    current = next(r for r in checked if "/formula/" in r.key)
    assert previous.state == State.PASS and previous.observed == current.observed
    assert current.state == State.UNKNOWN and "cache conflicts" in current.reason
    assert not complete(checked)

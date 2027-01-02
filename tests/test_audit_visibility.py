"""A readable worksheet can still conceal the evidence selected for a check."""

from io import BytesIO

import pytest
from openpyxl import Workbook

from axiom.checks import State
from axiom.checks.engineering import invariant
from axiom.checks.files import inspect_file
from axiom.checks.sheet_view import SheetVisibility
from tests.test_formula_visibility import altered
from tests.test_saved_formulas import OUT, sample, table


@pytest.mark.parametrize(
    "axis",
    [
        "hide 1",
        "hide 2",
        "hide A",
        "hide B",
        "hide C",
        "hide D",
        "hide E",
        "hide F",
        "hide G",
        "group",
        "hide H",
        "hide 9",
        "visible",
    ],
)
@pytest.mark.parametrize("formula", ["=Readings!A3", 2.25])
def test_every_material_input_and_reference_frame_of_a_balance_must_be_visible(formula, axis):
    raw = altered(sample(formula), "Balance", axis)
    checks = invariant(raw, OUT, **table())
    if axis in {"hide 9", "hide H", "visible"}:
        assert checks and all(c.state == State.PASS for c in checks)
    else:
        assert any(c.state == State.UNKNOWN and "conceal" in c.observed for c in checks)


@pytest.mark.parametrize(
    "axis",
    [
        "hide A",
        "hide B",
        "hide E",
        "hide H",
        "hide 1",
        "hide 2",
        "hide 9",
        "visible",
        "tab",
        "defaults",
    ],
)
def test_checking_headers_and_id_coverage_uses_only_the_requested_coordinates(axis):
    raw = altered(sample(), "Balance", axis)
    checks = inspect_file(
        OUT,
        raw,
        sheet="Balance",
        id_field="ID",
        ids=["P-01"],
        headers=["Frame", "t [s]"],
        required=["P-01", "Grid"],
    )
    by_name = {c.key.removeprefix("file/" + OUT + "/"): c for c in checks}
    for key, columns in [
        ("IDs", {"hide 1", "hide 2", "hide A"}),
        ("headers", {"hide 1", "hide B", "hide C"}),
        ("required/P-01", {"hide 2", "hide A"}),
        ("required/Grid", {"hide 2", "hide B"}),
    ]:
        c = by_name[key]
        assert c.state == (State.UNKNOWN if axis in columns | {"defaults", "tab"} else State.PASS)
        if c.state == State.UNKNOWN:
            assert "visib" in c.observed or "conceal" in c.observed


def workbook(rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "Proof"
    for row in rows:
        sheet.append(list(row))
    result = BytesIO()
    book.save(result)
    book.close()
    return result.getvalue()


@pytest.mark.parametrize(
    "axis", ["hide A", "hide B", "hide C", "hide 1", "hide 2", "hide 3", "hide 4", "visible"]
)
def test_expected_cells_and_repeated_phrases_have_distinct_visibility_requirements(axis):
    grid = [["ID", "Quantity"], ["A", "Inspect"], ["B", "Inspect"]]
    raw = altered(workbook(grid), "Proof", axis)
    checks = inspect_file(OUT, raw, sheet="Proof", required=["Inspect"], expected_rows=grid)
    (values,) = [c for c in checks if c.key.endswith("/values")]
    (word,) = [c for c in checks if c.key.endswith("/required/Inspect")]
    assert values.state == (State.PASS if axis in {"visible", "hide 4", "hide C"} else State.UNKNOWN)
    assert word.state == (State.UNKNOWN if axis == "hide B" else State.PASS)


@pytest.mark.parametrize("axis", ["hide 2", "hide B", "hide 1", "hide C", "visible"])
def test_concealed_unit_companions_and_hidden_identity_cannot_certify_balance(axis):
    grid = [
        [
            "key",
            "sec",
            "sec_unit",
            "sample",
            "sample_unit",
            "in",
            "in_unit",
            "out",
            "out_unit",
            "gain",
            "gain_unit",
        ],
        ["A", 1, "s", 1, "s", 10, "kg/s", 7, "kg/s", 3, "kg/s"],
    ]
    raw = altered(workbook(grid), "Proof", axis)
    checks = invariant(
        raw,
        OUT,
        method="mass_balance",
        expected_ids=["A"],
        applicable=True,
        sheet="Proof",
        id_column="key",
        columns={
            "time": "sec",
            "sample_time": "sample",
            "inflow": "in",
            "outflow": "out",
            "storage_rate": "gain",
        },
    )
    assert checks and (
        all(c.state == State.PASS for c in checks)
        if axis == "visible"
        else any(c.state == State.UNKNOWN for c in checks)
    )


@pytest.mark.parametrize("axis", ["hide A", "hide 2", "hide B", "visible"])
def test_missing_or_wrong_in_a_complete_read_is_not_made_less_definite(axis):
    raw = altered(workbook([["ID", "Count"], ["B", 5]]), "Proof", axis)
    checks = inspect_file(
        OUT,
        raw,
        sheet="Proof",
        id_field="ID",
        headers=["Code"],
        ids=["A"],
        expected_rows=[["ID", "Count"], ["B", 10]],
        required=["missing"],
    )
    bad = {c.key.rsplit("/", 1)[-1] for c in checks if c.state == State.FAIL}
    assert bad == {"headers", "IDs", "values", "missing"}


@pytest.mark.parametrize("hidden", ["hide 2", "hide A", "hide B", "hide H", "visible"])
def test_structural_checks_share_the_formula_inspection(monkeypatch, hidden):
    raw = altered(sample("=Readings!A3"), "Balance", hidden)

    def reject(*args, **kwargs):
        raise AssertionError("second XML dimension scan")

    monkeypatch.setattr(SheetVisibility, "read", reject)
    checks = inspect_file(
        OUT,
        raw,
        sheet="Balance",
        id_field="ID",
        ids=["P-01"],
        headers=["ID", "Frame"],
        required=["Grid"],
        formulas={"G2": dict(expression="=Readings!A3", value=2.25)},
    )
    assert all(
        "AssertionError" not in (c.observed + c.reason) and not c.key.endswith("/parser")
        for c in checks
    )
    unresolved = any(c.state == State.UNKNOWN for c in checks)
    assert unresolved == (hidden in {"hide 2", "hide A", "hide B"})
    assert all(c.state != State.FAIL for c in checks)


def test_dimension_only_tail_does_not_hide_blank_id_or_change_inner_coordinates():
    grid = [["ID", "Total"], ["A", 2], [None, None], ["B", 7]]
    raw = altered(workbook(grid), "Proof", "hide 8")
    checks = inspect_file(OUT, raw, sheet="Proof", id_field="ID", ids=["A", "B"], expected_rows=grid)
    assert any(c.key.endswith("/IDs") and c.state == State.FAIL for c in checks)
    assert any(c.key.endswith("/values") and c.state == State.PASS for c in checks)


@pytest.mark.parametrize("column", ["hide B", "hide H", "visible"])
def test_unused_column_mapping_cannot_change_balance_visibility(column):
    raw = altered(sample(), "Balance", column)
    rule = table()
    rule["columns"]["comment"] = "Unit note"
    checks = invariant(raw, OUT, **rule)
    if column == "hide B":
        assert any(c.state == State.UNKNOWN for c in checks)
    else:
        assert all(c.state == State.PASS for c in checks)

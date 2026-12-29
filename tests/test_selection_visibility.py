"""A numeric match in hidden worksheet cells is not a display confirmation."""

from io import BytesIO

import pytest
from openpyxl import Workbook

from axiom.checks.files import select_rows
from axiom.projection import Projection
from axiom.requirements import Contracts

PATH = "/app/ledger.xlsx"
TARGET = "/app/summary.tsv"
COLUMNS = ["Code", "Site"]
KEYS = ["0005", "R2"]
QUERY = dict(columns=COLUMNS, ids=KEYS, id_field="Code", sheet="Lines", header_row=3)
BRIEF = (
    "Read ledger.xlsx sheet Lines. Extract Code IDs 0005, R2 in this order. "
    "Write summary.tsv with columns Code, Site. Preserve literal values."
)


def excel(hide):
    book = Workbook()
    book.active.title = "Intro"
    book.active.row_dimensions[3].hidden = True
    grid = book.create_sheet("Lines")
    for row in [
        ["Cover"],
        ["Positions"],
        ["Code", "Site", "Unit", "Revision", "Memo"],
        ["R2", "T-2", "m", "A", "private"],
        ["R20", "T-3", "m", "B", "other"],
        ["0005", "L-5", "m", "D", "internal"],
    ]:
        grid.append(row)
    if type(hide) is int:
        grid.row_dimensions[hide].hidden = True
    elif hide == "default":
        grid.sheet_format.zeroHeight = True
    elif hide == "group":
        grid.column_dimensions.group("B", "D", hidden=True)
    elif hide:
        grid.column_dimensions[hide].hidden = True
    raw = BytesIO()
    book.save(raw)
    book.close()
    return raw.getvalue()


@pytest.mark.parametrize("hide", [3, 4, 6, "A", "B", "C", "D", "group", "default"])
def test_inspection_is_possible_but_never_an_export(hide):
    blob = excel(hide)
    inspected = select_rows(blob, PATH, **QUERY)
    assert inspected["visibility"] == "concealed" and "hidden" in inspected["warning"]
    assert inspected["rows"][0][:3] == [3, "0005", "L-5"]
    with pytest.raises(ValueError, match="conceal"):
        select_rows(blob, PATH, literal=True, **QUERY)
    with pytest.raises(ValueError, match="visible"):
        Projection.bind(Contracts.parse(BRIEF, "/app"), inspected, TARGET, COLUMNS, KEYS)


@pytest.mark.parametrize("hide", [1, 2, 5, "E", None])
def test_unrelated_cells_do_not_change_a_visible_copy(hide):
    rows = select_rows(excel(hide), PATH, literal=True, **QUERY)
    assert rows["visibility"] == "dimensions-checked" and "warning" not in rows
    copy = Projection.bind(Contracts.parse(BRIEF, "/app"), rows, TARGET, COLUMNS, KEYS)
    assert copy.render() == b"Code\tSite\r\n0005\tL-5\r\nR2\tT-2\r\n"
    with pytest.raises(ValueError):
        Projection.bind(
            Contracts.parse(BRIEF, "/app"), {**rows, "visibility": None}, TARGET, COLUMNS, KEYS
        )

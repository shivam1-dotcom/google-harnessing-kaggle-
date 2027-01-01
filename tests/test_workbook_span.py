"""A revised component must update a distance formula and its memo together."""

from io import BytesIO

import pytest
from openpyxl import load_workbook

from axiom.project import complete
from axiom.repair import Regression
from tests.memory import project

PRIMARY = "/app/offsets.csv"
BOOK = "/app/check.xlsx"
NOTE = "/app/length.md"
BASIS = "/app/key.txt"
TEXT = (
    "Read offsets.csv. Use the approved revision for perpendicular components. "
    "Create check.xlsx on sheet Check with live formulas for the length and twice the length. "
    "Write length.md and record the datum in key.txt."
)
ROWS = (
    "tag,value,unit,revision,status,supersedes\n"
    "x,3000,mm,R1,approved,\n"
    "y,400,cm,R1,approved,\n"
    "x,5,m,R2,approved,R1\n"
    "y,12000,mm,R2,approved,R1\n"
    "datum,9,m,R2,approved,\n"
)
FILES = {PRIMARY: ROWS.encode()}


def inputs(x, y):
    return [
        dict(
            key=k,
            unit=unit,
            value=v,
            sources=[dict(path="offsets.csv", match={"tag": k}, field="value")],
        )
        for k, v, unit in [("x", x, "mm"), ("y", y, "cm"), ("datum", 9, "m")]
    ]


def plan(x=3000, y=400, formula="sqrt(x**2+y**2)"):
    return dict(
        inputs=inputs(x, y),
        calculations=[
            dict(key="length", unit="m", expression=formula),
            dict(key="total", unit="mm", expression="length*2"),
        ],
        outputs=[
            dict(
                path="check.xlsx",
                sheet="Check",
                rows=[
                    ["x (mm)", "y (cm)", "length (m)", "twice (mm)"],
                    ["{{x}}", "{{y}}", "{{length:formula}}", "{{total:formula}}"],
                ],
            ),
            dict(path="length.md", text="Length {{length}} m. Twice {{total}} mm."),
            dict(path="key.txt", text="Datum {{datum}} m"),
        ],
    )


def reopen(files, x, y, expected):
    book = files[BOOK]
    values = []
    for cached in (True, False):
        w = load_workbook(BytesIO(book), data_only=cached)
        try:
            assert w.sheetnames == ["Check"] and w.calculation.fullCalcOnLoad
            rows = list(w["Check"].values)
            assert len(rows) == 2 and rows[1][:2] == (x, y)
            values.append(rows[1][2:])
        finally:
            w.close()
    assert values[0] == (expected, expected * 2000)
    root, double = values[1]
    assert root.startswith("=") and "SQRT(" in root and "A2" in root and "B2" in root
    assert double.startswith("=") and "C2" in double
    assert files[NOTE] == f"Length {expected} m. Twice {expected * 2000} mm.\n".encode()
    assert files[BASIS] == b"Datum 9 m\n"
    return root, double


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("formula", ["sqrt(x**2+y**2)", "sqrt(x*x+y*y)", "sqrt((x/2)**2+(y/2)**2)*2"])
async def test_exact_linked_root_recomputed_on_new_issue(policy, formula):
    p, mem = project(FILES, TEXT, policy)
    p.plan(**plan(formula=formula))
    await p.first_save()
    before = dict(p.saved)
    expressions = reopen(before, 3000, 400, 5)
    await p.audit()
    assert p.audit_complete and complete(p.checks) and p.repairs == 1
    assert p.changed == sorted([BOOK, NOTE])
    assert reopen(mem.files, 5000, 1200, 13) == expressions
    assert mem.files[PRIMARY] == FILES[PRIMARY]
    assert {k for step, k, _ in mem.promoted if step == 2} == {BOOK, NOTE}
    assert len([c for c in p.checks if "/formula/" in c.key]) == 2
    assert not complete(p.validate({**p.saved, BOOK: before[BOOK]}))


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
async def test_exact_value_preserved_and_no_rewrite_for_current_worksheet(policy):
    p, mem = project(FILES, TEXT, policy)
    await p.run(**plan(5000, 1200))
    assert complete(p.checks) and p.repairs == 0 and mem.step == 1
    reopen(mem.files, 5000, 1200, 13)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "formula", ["sqrt(x+y)", "sqrt(-(x*x+y*y))", "sqrt(x*x+y*y+2*x*x)", "sqrt(x*x+y*y)**0.5"]
)
async def test_ill_formed_or_non_rational_result_never_becomes_a_live_input(formula):
    p, mem = project(FILES, TEXT, "E")
    with pytest.raises(ValueError):
        await p.run(**plan(formula=formula))
    assert mem.files == FILES and not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["check.xlsx", "length.md"])
async def test_inconsistent_read_back_rolls_back_both_outputs(kind):
    p, mem = project(FILES, TEXT, "E")
    p.plan(**plan())
    await p.first_save()
    before = dict(p.saved)
    mem.corrupt = (2, sorted((BOOK, NOTE)).index("/app/" + kind))
    with pytest.raises(Regression):
        await p.audit()
    assert p.tx.rollbacks == 1 and not p.repairs and p.saved == before
    assert all(mem.files[k] == v for k, v in before.items())
    reopen(mem.files, 3000, 400, 5)

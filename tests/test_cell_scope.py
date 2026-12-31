"""An output-cell restriction cannot cancel an input-file prohibition."""

from io import BytesIO

import pytest
from openpyxl import load_workbook

from axiom.cell_scope import literal_only, needs_live_review
from axiom.columns import separate
from axiom.forms import blocked_input, describe, positive_inputs, prepare
from axiom.requirements import Contracts
from axiom.tools import LIVE, STATIC, catalog
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_forms import FILES, TEXT, values


def description(text):
    return next(
        tool["function"]["description"]
        for tool in catalog(text)
        if tool["function"]["name"] == "linked_outputs"
    )


@pytest.mark.parametrize(
    "instruction",
    [
        "No formulas.",
        "Formulas are prohibited.",
        "Do not enter any formula.",
        "Use numeric literals, not formulas.",
        "Write numbers rather than live formulas.",
        "Do not use worksheet formulas in the workbook.",
        "Please don't use formulas.",
        "All cells must be numeric values without spreadsheet formulas.",
        "No Excel formulas. No cell formulas.",
        "Use numeric cells only (no formulas).",
        "No formulas or linked cells.",
        "No formulas, please.",
        "Please avoid using formulae.",
        "Never include any formulas.",
    ],
)
def test_explicit_no_formula_preserves_literal_workflow(instruction):
    text = TEXT + "\n" + instruction
    c = Contracts.parse(text, "/app")
    assert literal_only(text) and not needs_live_review(text)
    assert describe(c).sheet == "Motion"
    assert separate(c) == (c, ())
    assert STATIC in description(text) and LIVE not in description(text)
    assert positive_inputs(c)


@pytest.mark.parametrize(
    "body",
    [
        "Use formulas.",
        "Only two formulas are needed.",
        "Avoid static cells. Use Excel formulas.",
        "No formulas in the first column.",
        "If no formulas are allowed, alert me.",
        "There must be no formula errors.",
        "Use no linked cells in A1.",
        "Keep the calculations live. Use linked cells.",
        "No formulas, except in row 7.",
        "Without formulas the result cannot be accepted.",
        "Formula-free section only.",
        "The sample file says no formulas.",
        "Please do not remove Excel formulas.",
        "Never use outdated formulas.",
        "Use constants instead of formulas in the first row.",
        "No formulas. Recalculate automatically.",
        "The following is an example:\nNo formulas.",
        "Do not use numeric values instead of formulas.",
        "Do not avoid using formulas.",
        "Use 'No Formulas' as the sheet name.",
        "No formulas?",
        "Use formulas in every calculated cell.",
        "Use numbers without formulas unless a design changes.",
        "If appropriate,\nno formulas.",
        "Do not use formulas.xlsx.",
        "No formulas.xml changes.",
        "No formulas in a.csv.",
        "Use formulas for column C and no formulas for A.",
        "Preserve dynamic cells.",
        "Do not use formulas. Write formulas in the last column.",
    ],
)
def test_any_other_scope_keeps_full_review(body):
    text = TEXT + "\n" + body
    assert needs_live_review(text) and not literal_only(text)
    assert describe(Contracts.parse(text, "/app")) is None
    assert LIVE in description(text)


@pytest.mark.parametrize(
    "ban",
    [
        "Do not use job.csv.",
        "Never read job.csv.",
        "Do not\nuse motion.txt.",
        "Do not read those measurements.",
        "Only if given permission, read job.csv.",
        "Only when given permission, use job.csv.",
        "Read job.csv only if I agree.",
        "Do not, under any circumstances, read job.csv.",
        "Avoid accessing the files. Do not load job.csv.",
        "Do not use formulas from job.csv.",
        "Do not use formulas or motion.txt.",
        "Never access the original file.",
        "Do not use job.csv for formulas.",
        "Do not use job.csv\nNo formulas.",
    ],
)
@pytest.mark.parametrize("order", [True, False])
def test_ban_always_dominates_worksheet_convenience(ban, order):
    clauses = [ban, "Do not use formulas."]
    text = TEXT + "\n" + "\n".join(clauses if order else reversed(clauses))
    assert blocked_input(text)
    assert not positive_inputs(Contracts.parse(text, "/app"))
    assert describe(Contracts.parse(text, "/app")) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "note", ["Do not use formulas.", "Store literal numeric cells (no Excel formulas)."]
)
async def test_static_book_is_real_numeric_and_reopened(note):
    text = TEXT + "\n" + note
    p, _ = project(FILES, text)
    form = await prepare(p.io, p.budget)
    by = values(form)
    plan = {"travel": by["value"], "speed": "travel / " + by["time"]}
    async with Model([[call("fill_table", plan, "issue")], "Saved."]) as m, server(m, "E") as url:
        ev = Evaluator(dict(FILES), text, m, real_storage=True)
        await ev.run(url)
    path = "/app/image.xlsx"
    book = load_workbook(BytesIO(ev.memory.files[path]), data_only=False)
    try:
        row = book["Motion"][2]
        assert all(v.data_type == "n" for v in row[1:])
        assert [v.value for v in row[1:]] == pytest.approx([1.87, 3.74])
    finally:
        book.close()
    assert ev.logs[-1]["form_saved"] and not ev.logs[-1]["check_failures"]
    assert any(path == x[1] for x in ev.memory.promoted)
    assert all(ev.memory.files[k] == v for k, v in FILES.items())
    assert ("read", path) in ev.memory.requests

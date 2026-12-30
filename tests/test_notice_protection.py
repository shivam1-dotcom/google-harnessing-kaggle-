"""No edits to the originals, no relaxation of the report or file conditions."""

import pytest

from axiom.forms import prepare_notice
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_notices import FILES, PATH, TEXT


def task(rule):
    return TEXT.replace("Read regional.csv and spot.csv.", "Consult spot.csv and regional.csv. " + rule)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        "Do not change either file.",
        "Never overwrite either register.",
        "Please don't modify either input file.",
        "Do not delete either record.",
        "NEVER ALTER EITHER ORIGINAL DOCUMENT.",
        "Leave either source file unchanged.",
        "Do not replace either file!\nState HOLD.",
    ],
)
async def test_edits_of_originals_are_distinct_from_report_alternatives(rule):
    p, m = project(FILES, task(rule))
    n = await prepare_notice(p.io, p.budget)
    assert n and n.offer and n.path == PATH
    assert bool(n.marker) == ("HOLD" in rule)
    assert set(n.versions) == set(FILES)
    for f in FILES:
        with pytest.raises(ValueError):
            p.io.contracts.permit(f)
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        "Do not read either file.",
        "Do not alter either file if they disagree.",
        "Choose either register.",
        "Do not change either input file. Use either an overview or a table.",
        "Do not change either file. State HOLD or PENDING, depending on the status.",
        "Do not change either file. Cite either measurement.",
        "Do not change either file. Use the exact format from the template.",
        "Before publication do not edit either file.",
        "Do not change either output file.",
        "Do not change either file. Describe either issue before deciding.",
        "Leave either file unchanged or supply the replacement.",
        "Do not edit either file. Do not use regional.csv.",
        "Do not alter either file, and compare both records.",
        "Do not change either file. Use no other text.",
    ],
)
async def test_other_alternatives_and_custom_requirements_keep_manual_handling(rule):
    p, m = project(FILES, task(rule))
    result = await prepare_notice(p.io, p.budget)
    assert not result or not result.offer
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("old", [True, False])
async def test_no_edit_note_served_with_independent_destination_guard(old):
    files = dict(FILES)
    if old:
        files[PATH] = b"Previous note"
    async with (
        Model([[call("save_discrepancy", {}, "ok")], "Issues unresolved.", "Done."]) as m,
        server(m, "E") as url,
    ):
        ev = Evaluator(files, task("Do not change either file."), m, real_storage=True)
        result = await ev.run(url)
    assert len(ev.memory.promoted) == int(not old)
    if old:
        assert ev.memory.files[PATH] == files[PATH]
    else:
        assert b"SP81" in ev.memory.files[PATH] and "disagree" in result
    assert all(ev.memory.files[k] == v for k, v in FILES.items())

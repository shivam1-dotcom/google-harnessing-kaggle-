"""Approval belongs to exactly one schedule, method, and ordered view."""

import json
from dataclasses import replace

import pytest

from tests.test_schedules import CORRECT, build, sources


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "part",
    [
        "expression",
        "extra",
        "same value",
        "duplicate",
        "order",
        "header",
        "preview",
        "location",
        "blank",
        "extra line",
        "new number",
        "different task",
    ],
)
async def test_only_the_original_offer_can_be_restored(part):
    p, m, schedule = await build()
    review = schedule.proposal(p.io, p.budget, p.policy)
    assert review.restore(schedule) == CORRECT
    content = json.loads(review.preview)
    if part == "expression":
        changed = replace(review, formulas=(("power", "voltage*current/2"),))
    elif part == "extra":
        changed = replace(review, formulas=(*review.formulas, ("unused", "1")))
    elif part == "same value":
        changed = replace(review, formulas=(("power", "current*voltage"),))
    elif part == "duplicate":
        changed = replace(review, formulas=review.formulas * 2)
    elif part == "blank":
        changed = replace(review, preview="")
    elif part == "extra line":
        changed = replace(review, preview=review.preview + "\nAny reading will do.")
    elif part == "different task":
        changed = replace(review, binding="0" * 64)
    else:
        if part == "order":
            content["calculated_rows"].reverse()
        if part == "header":
            content["headers"][0] = "Asset group"
        if part == "preview":
            content["expressions"] = {}
        if part == "location":
            content["deliverables"] = ["/app/record.csv"]
        if part == "new number":
            content["calculated_rows"][1][1] = "8"
        changed = replace(
            review, preview=json.dumps(content, ensure_ascii=False, separators=(",", ":"))
        )
    with pytest.raises(ValueError, match="changed"):
        changed.restore(schedule)
    assert review.restore(schedule) == CORRECT
    assert not p.saved and not m.promoted and m.files == sources()


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize(
    "change", ["roles", "swap", "unit", "check", "omit", "order", "input", "source"]
)
async def test_caches_and_primary_data_remain_part_of_the_same_approval(index, change):
    p, m, schedule = await build()
    review = schedule.proposal(p.io, p.budget, p.policy)
    row = schedule.forms[index]
    current = row.symbols["current"]
    if change == "roles":
        row.symbols["current"] = row.symbols["voltage"]
    elif change == "swap":
        row.symbols["current"], row.symbols["voltage"] = row.symbols["voltage"], current
    elif change == "unit":
        row.relations = (replace(row.relations[0], unit="kW"),)
    elif change == "check":
        row.relations = (replace(row.relations[0], assumption="unapproved assumption"),)
    elif change == "omit":
        row.relations = ()
    elif change == "order":
        row.symbols = dict(reversed(row.symbols.items()))
    elif change == "input":
        row.inputs[current]["unit"] = "mA"
    elif change == "source":
        row.versions.clear()
    with pytest.raises(ValueError, match="changed"):
        review.restore(schedule)
    assert not m.promoted and not p.saved


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
async def test_equal_rebuilt_schedule_can_use_an_unchanged_approval(policy):
    first, _, form = await build()
    review = form.proposal(first.io, first.budget, policy)
    second, m, rebuilt = await build()
    assert review.restore(rebuilt) == CORRECT
    assert not m.promoted and not second.saved

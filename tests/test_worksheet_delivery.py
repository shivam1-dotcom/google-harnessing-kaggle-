"""An editable proposal is an opt-in choice on the normal worker transport."""

import json
from io import BytesIO

import pytest
from openpyxl import load_workbook

from tests.simulator import Evaluator, Model, call, server
from tests.test_live_schedules import DEST, PROMPT
from tests.test_schedule_revision import AfterApproval
from tests.test_schedules import CORRECT, EXPECTED, REVISION, UPDATES, amended, sources

ENABLED = {"AXIOM_SHEET_REVIEW": "1"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    ["accept", "supply", "decline", "override", "batch", "inspect", "supersede", "changed", "prior"],
)
async def test_approval_stays_optional_and_scoped_on_disk(mode):
    decide = call("approve_schedule", {}, "user")

    def choose(request):
        if mode == "prior":
            ev.backing_file(DEST).write_bytes(b"independent")
        if mode == "supersede":
            ev.backing_file(UPDATES).write_bytes(ev.changed)
        return {
            "supply": [call("fill_table", CORRECT, "manual")],
            "decline": "No save.",
            "override": [call("approve_schedule", {"unit": "mW"}, "other")],
            "batch": [decide, call("approve_schedule", {}, "more")],
            "inspect": [call("show_tools", {}, "all")],
        }.get(mode, [decide])

    script = [
        choose,
        [decide] if mode == "inspect" else [call("finish_table", {}, "done")],
        "Stop.",
        "No change.",
    ]
    async with Model(script) as model, server(model, "E", injected=ENABLED) as url:
        cls = AfterApproval if mode == "changed" else Evaluator
        ev = cls(sources(), PROMPT, model, real_storage=True)
        ev.changed = amended({**REVISION, "Current [A]": "0.9"})
        answer = await ev.run(url)
    first = model.seen[0]
    assert {t["function"]["name"] for t in first["tools"]} == {
        "approve_schedule",
        "fill_table",
        "show_tools",
    }
    assert "worksheet_rows" in first["messages"][0]["content"]
    view = json.loads(
        first["messages"][1]["content"].split("Resolved input variables from the named files\n", 1)[1]
    )
    assert view["worksheet_rows"][1][0] == "004"
    metrics = next(s for s in ev.logs if s.get("event") == "usage_summary")
    assert metrics["schedule_offered"]
    assert metrics["schedule_accepted"] == (mode in {"accept", "changed"})
    if mode not in {"accept", "supply", "changed"}:
        assert not ev.memory.promoted
        assert ev.memory.files.get(DEST) == (b"independent" if mode == "prior" else None)
        return
    assert ev.memory.files["/app/values.csv"] == EXPECTED
    assert len(ev.memory.promoted) == 3
    book = load_workbook(BytesIO(ev.memory.files[DEST]), read_only=True)
    try:
        assert [list(row) for row in book.active.values] == [
            view["worksheet_headers"],
            *view["worksheet_rows"],
        ]
    finally:
        book.close()
    if mode == "changed":
        assert ev.memory.files[UPDATES] == ev.changed
        assert "Schedule review required" in answer
    else:
        assert all(ev.memory.files[k] == v for k, v in sources().items())
        assert "Verified schedule" in answer


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "policy,value,menu",
    [("B", "1", "guided"), ("E", "1", "full"), ("D", "0", "guided"), ("C", "yes", "guided")],
)
async def test_comparison_arms_do_not_accidentally_receive_an_approval(policy, value, menu):
    script = [[call("approve_schedule", {}, "attempt")], "Stop.", "Stop."]
    settings = {"AXIOM_SHEET_REVIEW": value, "AXIOM_INTERFACE": menu}
    async with Model(script) as model, server(model, policy, injected=settings) as url:
        ev = Evaluator(sources(), PROMPT, model)
        await ev.run(url)
    assert all(
        "approve_schedule" not in [t["function"]["name"] for t in req["tools"]] for req in model.seen
    )
    assert not ev.memory.promoted and ev.memory.files == sources()

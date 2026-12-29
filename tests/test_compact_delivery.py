"""Only a deliberate, in-scope action may publish a report or close a schedule."""

import json

import pytest

from axiom.checks import State
from axiom.forms import prepare, prepare_notice
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_forms import FILES as ORIGIN
from tests.test_forms import TEXT as REQUIREMENTS
from tests.test_forms import values
from tests.test_notices import FILES, PATH, TEXT

REPORT = TEXT.replace("include the joint", "state PENDING, include the joint")
CHOICE = [call("save_discrepancy", {}, "note")]


@pytest.mark.asyncio
async def test_published_notice_contains_only_allowed_identifiers_and_factual_hold():
    async with Model([CHOICE, "Held."]) as model, server(model, "E") as url:
        ev = Evaluator(FILES, REPORT, model, real_storage=True)
        await ev.run(url)
    assert set(ev.memory.files) >= {PATH}
    raw = ev.memory.files[PATH]
    assert all(label in raw for label in [b"PENDING", b"Q03", b"V9", b"SP81"])
    assert not any(value in raw for value in [b"185", b"0.27", b"270"])
    assert any(t["function"]["name"] == "write_file" for t in model.seen[0]["tools"])
    assert len(ev.memory.promoted) == 1
    assert ev.logs[-1]["conflicting_issues"] and ev.logs[-1]["check_failures"] == 0


@pytest.mark.asyncio
async def test_prescribed_marker_is_required_and_cannot_be_overridden():
    p, _ = project(FILES, REPORT)
    notice = await prepare_notice(p.io, p.budget)
    assert notice.citations(b"Q03 V9 SP81").state == State.FAIL
    assert notice.citations(b"Q03 V9 SP81 PENDING").state == State.PASS
    assert notice.citations(b"Q03 V9 SP81 PENDING2").state == State.FAIL
    assert notice.citations(notice.draft()).state == State.PASS
    other, _ = project(FILES, TEXT)
    assert b"PENDING" not in (await prepare_notice(other.io, other.budget)).draft()


@pytest.mark.asyncio
async def test_no_publication_when_unrequested_or_different_destination():
    for script, task in [
        (["No action.", "No action."], REPORT),
        ([CHOICE, "Not saved.", "Not saved."], REPORT + " Prefer the regional report."),
        ([[call("save_discrepancy", {"path": "other.txt"}, "bad")], "None.", "None."], REPORT),
    ]:
        async with Model(script) as model, server(model, "E") as url:
            ev = Evaluator(FILES, task, model)
            await ev.run(url)
        assert not ev.memory.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        "Do not state HOLD.",
        "Avoid the status HOLD.",
        "Never mark BLOCKED. State HOLD.",
        "Only as an example, state UNKNOWN.",
        "State HOLD or PENDING, depending on your judgement.",
        "Use the exact string in the following template.",
    ],
)
async def test_uncertain_or_prohibited_marker_requires_an_explicit_draft(extra):
    p, _ = project(FILES, TEXT + "\n" + extra)
    note = await prepare_notice(p.io, p.budget)
    assert note is None or not note.offer


@pytest.mark.asyncio
async def test_a_filename_cannot_impose_a_status():
    p, _ = project(FILES, TEXT.replace("decision.md", "PENDING.txt"))
    note = await prepare_notice(p.io, p.budget)
    assert note and not note.marker


@pytest.mark.asyncio
async def test_notice_cannot_replace_existing_user_work():
    current = {**FILES, PATH: b"owner's note\n"}
    async with Model([CHOICE, "Unchanged.", "No further action."]) as model, server(model, "E") as url:
        ev = Evaluator(current, REPORT, model, real_storage=True)
        await ev.run(url)
    assert not ev.memory.promoted and ev.memory.files[PATH] == b"owner's note\n"


async def draft():
    p, _ = project(ORIGIN, REQUIREMENTS)
    f = await prepare(p.io, p.budget)
    alias = values(f)
    return [call("fill_table", dict(travel=alias["value"], speed="travel/" + alias["time"]), "save")]


def tools(messages):
    return {t["function"]["name"] for t in messages["tools"]}


@pytest.mark.asyncio
async def test_reconciled_receipt_uses_computed_facts_and_approved_revisions():
    async with (
        Model([await draft(), [call("finish_table", {}, "end")], "unused"]) as model,
        server(model, "E") as url,
    ):
        ev = Evaluator(ORIGIN, REQUIREMENTS, model, real_storage=True)
        answer = await ev.run(url)
    assert "finish_table" not in tools(model.seen[0])
    assert {"finish_table", "show_tools"} <= tools(model.seen[1])
    assert len(model.seen) == 2
    assert all(
        word in answer
        for word in ("Travel", "1.87 m", "3.74 m/s", "J8", "T14", "job.csv", "image.xlsx")
    )
    assert "J3" not in answer and "unverified approval" not in answer
    assert ev.logs[-1]["table_receipt"] and not ev.logs[-1]["check_failures"]


@pytest.mark.asyncio
async def test_dirty_source_disables_final_receipt_and_never_claims_clean():
    def change(request):
        ev.memory.files["/app/job.csv"] = ORIGIN["/app/job.csv"].replace(b"1870", b"2120")
        return [call("finish_table", {}, "end")]

    async with (
        Model([await draft(), change, "Source changed.", "Source changed."]) as model,
        server(model, "E") as url,
    ):
        ev = Evaluator(ORIGIN, REQUIREMENTS, model)
        answer = await ev.run(url)
    assert "evidence/" in answer and len(model.seen) > 2
    assert not ev.logs[-1]["table_receipt"] and len(ev.memory.promoted) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_text",
    [
        "Explain the assumptions in your final answer.",
        "Reply with only the word READY.",
        "Compare the options and justify the governing solution.",
    ],
)
async def test_extra_prose_requires_model_response(request_text):
    async with Model([await draft(), "READY"]) as model, server(model, "E") as url:
        ev = Evaluator(ORIGIN, REQUIREMENTS + "\n" + request_text, model)
        answer = await ev.run(url)
    assert "finish_table" not in tools(model.seen[1])
    assert "READY" in answer
    assert "fill_table" in json.dumps(model.seen[0]["tools"])


@pytest.mark.asyncio
async def test_fresh_general_review_arm_keeps_its_normal_review():
    async with Model([await draft(), "First.", "Reviewed."]) as model, server(model, "B") as url:
        ev = Evaluator(ORIGIN, REQUIREMENTS, model)
        answer = await ev.run(url)
    assert "finish_table" not in tools(model.seen[1])
    assert len(model.seen) == 3 and "Reviewed." in answer

"""Retain disputed and governing records through a context restart and a disk save."""

import io
import json

import openpyxl
import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_disputed_issue import alert, inputs
from tests.test_issue_notices import schedule


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("conflict", [True, False])
async def test_reviewed_file_group_after_a_context_restart(policy, conflict):
    notice = alert("withdrawn", "json", revision="R2" if conflict else "R9")
    files, text, plan = inputs("recalls.json", notice)
    await check_review(policy, conflict, files, text, plan)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("conflict", [True, False])
async def test_non_numeric_notice_after_a_context_restart(policy, conflict):
    files, text, plan = schedule("json", name="recalls", revision="R2" if conflict else "R9")
    await check_review(policy, conflict, files, text, plan)


async def check_review(policy, conflict, files, text, plan):
    files["/app/appendix.txt"] = b"q" * 20000
    script = [
        [call("linked_outputs", plan, "save")],
        [call("read_file", dict(path="appendix.txt"), "appendix")],
        "context",
        [call("session_state", dict(section="projects", page=0), "state")],
        "Check the issue record.",
        "Check the issue record.",
    ]
    async with (
        Model(script) as model,
        server(model, policy, injected={"AXIOM_INTERFACE": "full"}) as url,
    ):
        job = Evaluator(files, text, model, real_storage=True)
        response = await job.run(url)
    assert len(job.completed) == 1 and not model.errors
    assert all(job.memory.files[k] == v for k, v in files.items())
    assert job.logs[-1]["repairs"] == int(not conflict)
    expected = 48 if conflict else 52
    assembled = job.memory.files
    assert f"{expected} kN".encode() in assembled["/app/memo.md"]
    assert int(assembled["/app/calculation.csv"].splitlines()[1].split(b",")[2]) == expected
    sheet = openpyxl.load_workbook(io.BytesIO(assembled["/app/schedule.xlsx"]), data_only=True)
    try:
        assert [sheet.active.cell(2, column).value for column in (3, 4, 5)] == [
            expected,
            expected / 2,
            expected / 2,
        ]
    finally:
        sheet.close()
    assert len([p for _, p, _ in job.memory.promoted if p == "/app/unrelated.txt"]) == 1
    assert len(model.seen) >= 5 and model.seen[3]["messages"][1]["content"] == text
    if conflict:
        transcript = json.dumps(model.seen[3]["messages"])
        for word in ("recalls.json", "R2", "withdrawn", "approved", "conflicting"):
            assert word in transcript
        assert "Unresolved" in response and job.logs[-1]["unknown_checks"] > 0
    else:
        assert job.logs[-1]["unknown_checks"] == job.logs[-1]["check_failures"] == 0

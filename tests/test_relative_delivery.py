"""An equation and its direction still need a decision over the real worker wire."""

import json

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_relative_change import OUT, SCALED, TARGET
from tests.test_relative_records import HEADER, NEW, OLD, RELATED, REQUEST, TABLE

DATA = (HEADER + OLD + NEW + RELATED).encode()


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("output", [OUT, SCALED])
async def test_approve_relative_change_once(policy, output):
    async with Model([[call("save_result", {}, "approve")]]) as model, server(model, policy) as url:
        runner = Evaluator({TABLE: DATA}, REQUEST + output, model, real_storage=True)
        await runner.run(url)
    assert len(model.seen) == 1
    first = model.seen[0]
    assert [t["function"]["name"] for t in first["tools"]] == ["save_result", "show_tools"]
    text = first["messages"][-1]["content"]
    assert '"reference":"initial"' in text
    assert "R-3" in text and "R-03" not in text
    assert "(initial - final) / initial" in text
    assert runner.memory.files[TABLE] == DATA
    assert runner.memory.files[TARGET] == b"20\n"
    assert runner.memory.promoted == [(1, TARGET, b"20\n")]
    assert runner.logs[-1]["quantity_verified"] and runner.logs[-1]["calls"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["stale", "withhold", "overwrite", "argument", "inspect"])
async def test_no_promotion_without_current_evidence_and_approval(event):
    def respond(request):
        assert "save_result" in json.dumps(request["tools"])
        if event == "stale":
            runner.memory.files[TABLE] = DATA.replace(b"5,14400", b"10,28800")
        if event == "overwrite":
            runner.memory.files[TARGET] = b"prior"
        if event == "withhold":
            return "Review required."
        if event == "inspect":
            return [call("show_tools", {}, "expand")]
        return [call("save_result", {"value": 20} if event == "argument" else {}, "accept")]

    async with Model([respond, "Pending.", "Recheck.", "Stop."]) as model, server(model, "E") as url:
        runner = Evaluator({TABLE: DATA}, REQUEST + SCALED, model)
        await runner.run(url)
    assert runner.memory.files.get(TARGET) == (b"prior" if event == "overwrite" else None)
    assert runner.memory.files[TABLE] == (
        DATA.replace(b"5,14400", b"10,28800") if event == "stale" else DATA
    )
    assert not runner.memory.promoted and not runner.logs[-1]["quantity_verified"]

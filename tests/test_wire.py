import pytest

from axiom.checks.sources import spreadsheet
from tests.fixtures import beam
from tests.simulator import Evaluator, Model, call, server


@pytest.mark.asyncio
async def test_verbatim_short_answer_after_file_checks():
    script = [
        [call("write_file", {"path": "note.txt", "content": "Issued report\n"}, "add-note")],
        "finished",
    ]
    async with Model(script) as model, server(model, "C") as url:
        ev = Evaluator({}, "Create note.txt. Reply with the word finished and stop.", model)
        assert await ev.run(url) == "finished"
        assert ev.memory.files["/app/note.txt"] == b"Issued report\n"
        model.script = ["finished", "finished"]
        missing = Evaluator({}, "Create note.txt. Reply with the word finished and stop.", model)
        assert "Unresolved" in await missing.run(url)


@pytest.mark.asyncio
async def test_production_entrypoint():
    files, instruction, plan = beam()
    script = [
        [call("read_file", {"path": "z.csv"}, "alpha"), call("read_file", {"path": "a.csv"}, "beta")],
        [call("linked_outputs", plan, "compute")],
        "Delivered the linked outputs.",
    ]
    async with Model(script) as model, server(model) as url:
        task = Evaluator(files, instruction, model, real_storage=True, write_cap=1200)
        final = await task.run(url)
        assert "memo.md" in final and "Unresolved" not in final, final
        assert len(model.seen) == 3 and not model.script
        assert model.seen[0]["reasoning_effort"] == "xhigh"
        calls = model.seen[1]["messages"][2]["tool_calls"]
        assert [c["id"] for c in calls] == ["alpha", "beta"]
        assert calls[0]["extra_content"]["google"]["thought_signature"] == "opaque-alpha"
        assert [m["tool_call_id"] for m in model.seen[1]["messages"] if m["role"] == "tool"] == [
            "alpha",
            "beta",
        ]
        assert any(t["function"]["name"] == "linked_outputs" for t in model.seen[0]["tools"])
        assert sum(f["type"] == "usage" for f in task.frames) == 3
        assert all(
            f["cache_read_tokens"] == 40 and f["input_tokens"] == 110
            for f in task.frames
            if f["type"] == "usage"
        )
        assert task.logs[-1]["repairs"] == 1
        assert spreadsheet(task.memory.files["/app/schedule.xlsx"])[1][1] == ["S1", 6.5, 52, 26, 26]
        assert b"Left 26 kN" in task.memory.files["/app/memo.md"]
        assert b"6.5,8,52,26,26" in task.memory.files["/app/calculation.csv"]
        assert any(
            b"48 kN" in raw for i, p, raw in task.memory.promoted if p.endswith("memo.md") and i == 1
        )
        assert sum(p.endswith("/unrelated.txt") for _, p, _ in task.memory.promoted) == 1
        assert any(m.get("append") for m in task.frames)
        print(
            "startup_s",
            round(model.startup, 4),
            "session_s",
            round(task.wall, 4),
            "frames",
            len(task.frames),
            task.logs[-1],
        )


@pytest.mark.asyncio
async def test_cancel_stalled_model():
    async with Model(["stall"]) as model, server(model) as url:
        task = Evaluator({}, "Check the work.", model)
        await task.run(url, cancel=True)
        assert task.cancel_latency < 3 and len(model.seen) == 1
        await __import__("asyncio").wait_for(model.closed.wait(), 3)
        print("cancel_s", round(task.cancel_latency, 4))

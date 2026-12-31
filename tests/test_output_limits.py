"""A length-limited turn is wholly untrusted, even if a prefix parses."""

import json

import pytest

from tests.simulator import CutOff, Evaluator, Model, call, server


def write(value, key):
    return call("write_file", {"path": "result.txt", "content": value}, key)


@pytest.mark.asyncio
async def test_size_recovery_drops_even_valid_prefix_calls_and_bills_all_attempts():
    step = CutOff(
        [write("DISCARD-WHOLE-TURN", "would-write"), call("bash", '{"command":"incomplete', "partial")]
    )
    script = [step, [write("final", "fresh")], "finished"]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(
            {"/app/private.txt": b"original"}, "Write final to result.txt.", model, real_storage=True
        )
        await ev.run(url)
    assert len(model.seen) == 3
    assert len(ev.completed) == 1
    assert ev.memory.files["/app/result.txt"] == b"final"
    assert ev.memory.files["/app/private.txt"] == b"original"
    assert [item[2] for item in ev.memory.promoted] == [b"final"]
    assert len([x for x in ev.frames if x["type"] == "exec"]) == 1
    changed = json.dumps(model.seen[1])
    assert "DISCARD-WHOLE-TURN" not in changed and "partial" not in changed
    assert "smaller" in changed
    assert model.seen[0]["messages"] != model.seen[1]["messages"]
    totals = ev.logs[-1]
    assert totals["tool_calls"] == totals["output_recoveries"] == 1
    assert totals["observed_tokens"] == 3 * 125
    assert totals["model_errors"] == ["output limit"]


@pytest.mark.asyncio
async def test_second_overflow_without_a_new_version_returns_best_verified_work():
    capped = CutOff([write("unverified", "never")])
    script = [[write("stable", "saved")], capped, capped, [write("unexpected", "extra")]]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator({}, "Write stable to result.txt.", model, real_storage=True)
        await ev.run(url)
    assert len(model.seen) == 3
    assert ev.memory.files["/app/result.txt"] == b"stable"
    assert len(ev.memory.promoted) == 1
    assert len(ev.completed) == 1
    assert ev.logs[-1]["output_recoveries"] == 1
    assert ev.logs[-1]["observed_tokens"] == 375


@pytest.mark.asyncio
async def test_more_headroom_only_after_genuine_verified_progress():
    capped = CutOff([write("unverified", "never")])
    script = [capped, [write("stable", "saved")], capped, "finished"]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator({}, "Write stable to result.txt.", model, real_storage=True)
        await ev.run(url)
    assert len(model.seen) == 4
    assert ev.memory.files["/app/result.txt"] == b"stable"
    assert len(ev.memory.promoted) == 1
    assert ev.logs[-1]["output_recoveries"] == 2
    assert ev.logs[-1]["observed_tokens"] == 500


@pytest.mark.asyncio
async def test_reading_alone_does_not_permit_an_overflow_loop():
    capped = CutOff([write("unverified", "never")])
    script = [capped, [call("read_file", {"path": "a.txt"}, "read")], capped, [write("wrong", "extra")]]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator({"/app/a.txt": b"project"}, "Read a.txt. Write result.txt.", model)
        await ev.run(url)
    assert len(model.seen) == 3 and len(ev.completed) == 1
    assert "/app/result.txt" not in ev.memory.files
    assert ev.logs[-1]["output_recoveries"] == 1

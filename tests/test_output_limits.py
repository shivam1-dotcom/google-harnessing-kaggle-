"""A length-limited turn is wholly untrusted, even if a prefix parses."""

import json

import pytest

from tests.simulator import CutOff, Evaluator, Model, call, server


def write(value, key):
    return call("write_file", {"path": "result.txt", "content": value}, key)


@pytest.mark.asyncio
async def test_size_recovery_drops_even_valid_prefix_calls_and_bills_all_attempts():
    # Test both identifiers and both payloads. Common words such as
    # "partial" can also appear in the static tool descriptions.
    first_id = "discard-prefix-tool-id"
    broken_id = "discard-incomplete-tool-id"
    first_text = "DISCARD-WHOLE-TURN"
    fragment = "DISCARD-UNCLOSED-ARGUMENT"
    step = CutOff([write(first_text, first_id), call("bash", '{"command":"' + fragment, broken_id)])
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
    for marker in (first_id, broken_id, first_text, fragment):
        assert marker not in changed
    assert model.seen[1]["tools"] == model.seen[0]["tools"]
    assert model.seen[1]["messages"][:-1] == model.seen[0]["messages"]
    assert model.seen[1]["messages"][-1]["role"] == "user"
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

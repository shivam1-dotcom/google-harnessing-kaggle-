"""Only evidence changes, never JSON spelling, should purchase more work."""

import pytest

from axiom.control import StopRule
from tests.simulator import Evaluator, Model, call, server


def test_repeating_one_success_with_different_errors_is_not_progress():
    monitor = StopRule()
    for i in range(3):
        assert monitor.record("draft", "draft", [("same", True), (str(i), False)]) == (i == 2)
    assert monitor.stalled == 2


def test_new_destination_permits_review_and_repeated_version_does_not():
    monitor = StopRule()
    assert not monitor.record("empty", "empty", [("read", True)])
    assert not monitor.record("empty", "saved", [("write", True)])
    assert not monitor.record("saved", "saved", [("read", True)])
    assert not monitor.record("saved", "empty", [("rollback", True)])
    assert monitor.record("empty", "empty", [("read", True)])


def test_detector_bounded_and_batch_order_independent():
    monitor = StopRule()
    for i in range(9000):
        assert not monitor.record("stable", "stable", [(str(i), True)])
    assert len(monitor.seen) <= 8192
    assert not monitor.record("stable", "stable", [("left", True), ("right", True)])
    assert monitor.record("stable", "stable", [("right", True), ("left", True)])


def read(n, path="index.txt"):
    return call("read_file", {"path": path}, "read-" + str(n))


def save(n):
    return call("write_file", {"path": f"note-{n}.txt", "content": "Observed\n"}, "write-" + str(n))


@pytest.mark.asyncio
async def test_committed_file_changes_state_and_repeat_still_stops():
    files = {"/app/index.txt": b"Observed\n"}
    script = [[read(0)], [save(1)], [read(1)], [save(2)], [read(2)], [read(3)]]
    async with Model(script) as model, server(model, "E") as url:
        task = Evaluator(dict(files), "Read index.txt. Write note-1.txt and note-2.txt.", model)
        await task.run(url)
    assert len(model.seen) == 6 and len(task.completed) == 1
    assert task.memory.files["/app/index.txt"] == files["/app/index.txt"]
    assert {k for _, k, _ in task.memory.promoted} == {"/app/note-1.txt", "/app/note-2.txt"}
    assert task.logs[-1]["stop_reason"] == "stalled"
    assert task.logs[-1]["exit_reviews"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["./index.txt", "/app/index.txt", "index.txt"])
async def test_relative_path_and_json_order_do_not_reset_a_loop(second):
    script = [
        [call("read_file", {"start": 1, "path": "index.txt"}, "first")],
        [call("read_file", {"path": second, "start": 1}, "second")],
    ]
    async with Model(script) as model, server(model, "E") as url:
        task = Evaluator({"/app/index.txt": b"Observed\n"}, "Read index.txt.", model)
        await task.run(url)
    assert len(model.seen) == 2 and task.logs[-1]["stop_reason"] == "stalled"


@pytest.mark.asyncio
async def test_verify_elapsed_time_is_not_new_evidence():
    check = {"path": "note-1.txt"}
    script = [[save(1)], [call("verify_file", check, "v1")], [call("verify_file", check, "v2")]]
    async with Model(script) as model, server(model, "E") as url:
        task = Evaluator({}, "Write note-1.txt.", model)
        await task.run(url)
    assert len(model.seen) == 3 and task.logs[-1]["stop_reason"] == "stalled"
    assert len(task.memory.promoted) == 1


@pytest.mark.asyncio
async def test_full_survey_reaches_commit_after_three_hundred_unique_observations():
    paths = [f"entry_{n}.txt" for n in range(301)]
    script = [[read(i, path)] for i, path in enumerate(paths)]
    script.extend([[save(1)], "Finished."])
    opts = {"AXIOM_TOKEN_CAP": "500000", "COMPACT_AT_TOKENS": "4096"}
    async with Model(script) as model, server(model, "E", injected=opts) as url:
        task = Evaluator(
            {"/app/" + k: b"Observed\n" for k in paths}, "Check the entries. Write note-1.txt.", model
        )
        await task.run(url)
    assert task.memory.files["/app/note-1.txt"] == b"Observed\n"
    assert len(model.seen) == 303 and task.logs[-1]["rounds"] == 303
    assert len(task.memory.promoted) == 1
    assert task.logs[-1]["stop_reason"] == "worker"
    assert task.logs[-1]["observed_tokens"] == 125 * 303

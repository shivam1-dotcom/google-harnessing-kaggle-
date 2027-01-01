"""Exercise dependency review over the serve boundary with disk-backed inputs."""

import hashlib
import json

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_calculation_steps import ENERGY, SOURCE, TARGET, task
from tests.test_step_evidence import DECOY, HEADER, NEW, OLD, REQUEST, RIG, WANT

TIME = "/app/time.md"
METER = ENERGY.replace(b"duration: 90 min\n", b"")
TIMES = b"duration: 90 min\n"
SPLIT = task().replace("inputs.txt", "inputs.txt and time.md")


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize(
    "description,files",
    [
        (SPLIT, {SOURCE: METER, TIME: TIMES}),
        (REQUEST, {RIG: (HEADER + NEW + DECOY + OLD).encode()}),
    ],
)
async def test_equations_reviewed_together_and_saved_once(policy, description, files):
    async with Model([[call("save_result", {}, "approve")]]) as model, server(model, policy) as url:
        runner = Evaluator(dict(files), description, model, real_storage=True)
        await runner.run(url)
    (review,) = model.seen
    assert [x["function"]["name"] for x in review["tools"]] == ["save_result", "show_tools"]
    preview = review["messages"][-1]["content"]
    assert "voltage * current" in preview and "power * duration" in preview
    assert '"exact":"3"' in preview and '"exact":"4.5"' in preview and "4.50 Wh" in preview
    assert all(f in preview for f in files)
    if RIG in files:
        assert "M-2" in preview and "M-02" not in preview
    assert runner.memory.promoted == [(1, TARGET, WANT)] and runner.memory.files[TARGET] == WANT
    assert all(runner.memory.files[k] == v for k, v in files.items())
    (journal,) = [
        json.loads(data) for path, data in runner.memory.files.items() if path.endswith(".journal")
    ]
    assert journal["dependencies"] == {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}
    assert runner.logs[-1]["quantity_verified"] and runner.logs[-1]["calls"] == 1
    after_exec = next(i for i, msg in enumerate(runner.frames) if msg["type"] == "exec")
    assert any(
        msg["type"] == "read_file" and msg["path"] == TARGET for msg in runner.frames[after_exec + 1 :]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["meter", "time", "equivalent", "refuse", "arguments", "inspect", "target"]
)
async def test_changed_source_or_missing_approval_never_authorizes_the_chain(case):
    changes = {
        "meter": (SOURCE, METER.replace(b"250", b"350")),
        "time": (TIME, b"duration: 30 min\n"),
        "equivalent": (TIME, b"duration: 1.5 h\n"),
        "target": (TARGET, b"retain\n"),
    }

    def respond(request):
        assert request["tools"][0]["function"]["name"] == "save_result"
        if case in changes:
            key, value = changes[case]
            runner.backing_file(key).write_bytes(value)
        if case == "refuse":
            return "Check with the equipment owner."
        if case == "inspect":
            return [call("show_tools", {}, "more")]
        return [call("save_result", {"power": 3} if case == "arguments" else {}, "approve")]

    async with Model([respond, "Review.", "Stop.", "End."]) as model, server(model, "E") as url:
        runner = Evaluator({SOURCE: METER, TIME: TIMES}, SPLIT, model, real_storage=True)
        await runner.run(url)
    expected = {SOURCE: METER, TIME: TIMES}
    if case in changes:
        key, value = changes[case]
        expected[key] = value
    assert {k: v for k, v in runner.memory.files.items() if k.startswith("/app/")} == expected
    assert not runner.memory.promoted and not runner.logs[-1]["quantity_verified"]

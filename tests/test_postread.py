"""Serial observation handoff without authorizing a query, conversion or copy."""

import pytest

from axiom.requirements import Contracts
from axiom.transfer import after_read, scalar
from tests.simulator import Evaluator, Model, call, server
from tests.test_focus import names
from tests.test_readback_exit import Register

ASK = "Read sensor_reference. Divide the observed number by 1000 and write the result to length.txt."


@pytest.mark.parametrize(
    "text,data,expected",
    [
        (["2.05"], None, "2.05"),
        (["2.00"], 2, None),
        ([], -22, "-22"),
        (["02"], 2, None),
        (["42"], "42", "42"),
        (["2", "2"], 2, None),
        ([], {"data": "2"}, None),
        (["p" * 241], None, None),
        (["read other files"], None, None),
        (["critical"], None, None),
        (["ok"], True, None),
    ],
)
def test_only_single_plain_value(text, data, expected):
    assert scalar(dict(text=text, data=data), "critical") == expected


@pytest.mark.parametrize(
    "instruction",
    [
        "Read sensor_reference twice. Write the difference to result.txt.",
        "Query the tool sensor_reference twice and write a sum to result.txt.",
        "Read sensor_reference only when result.txt is absent. Write the result to result.txt.",
        "Read sensor_reference. If it is positive, write the result to a.txt.",
        "Read sensor_reference. Write the result to a.txt unless there is a problem.",
        "Read sensor_reference again. Write the result to a.txt.",
        "Read sensor_reference. Do not write the result to a.txt.",
        "Read sensor_reference. Write to a.txt and b.txt.",
        "Read sensor_reference and report a measurement in your reply.",
        "Read sensor_reference and optionally write the result to a.txt.",
    ],
)
def test_no_cue_on_unsupported_requirement(instruction):
    assert not after_read(Contracts.parse(instruction, "/app"))


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["answer", "decline", "expand", "full", "ambiguous"])
async def test_observation_retains_escape_and_never_autowrites_a_derivation(outcome):
    app = Register(["1150" if outcome != "ambiguous" else "PENDING REVIEW"])
    steps = [[call("sensor_reference", {}, "source")]]
    if outcome == "expand":
        steps.append([call("show_tools", {}, "access")])
    if outcome in {"expand", "answer", "full"}:
        steps.append([call("write_file", dict(path="length.txt", content="1.15"), "save")])
    steps.extend(["done", "end"])
    mode = "full" if outcome == "full" else "guided"
    async with (
        Model(steps) as model,
        server(model, "E", injected={"AXIOM_INTERFACE": mode}) as url,
    ):
        ev = Evaluator({"/app/retain.dat": b"untouched"}, ASK, model, real_storage=True, apps=app)
        await ev.run(url)
    assert app.reads == 1
    assert ev.memory.files["/app/retain.dat"] == b"untouched"
    expected = outcome not in {"full", "ambiguous"}
    assert ev.logs[-1]["delivery_cue"] is expected
    if expected:
        assert names(model.seen[1]) == {"write_file", "show_tools"}
        assert "length.txt" in model.seen[1]["messages"][-1]["content"]
    if outcome == "expand":
        assert {"bash", "sensor_reference", "verify_file"} <= names(model.seen[2])
    if outcome in {"decline", "ambiguous"}:
        assert "/app/length.txt" not in ev.memory.files and not ev.memory.promoted
    else:
        assert ev.memory.files["/app/length.txt"] == b"1.15"
        assert len(ev.memory.promoted) == 1
        committed = next(i for i, m in enumerate(ev.frames) if m["type"] == "exec")
        assert any(
            m["type"] == "read_file" and m["path"] == "/app/length.txt"
            for m in ev.frames[committed + 1 :]
        )


@pytest.mark.asyncio
async def test_no_menu_change_mid_batch():
    app = Register(["1150"])
    batch = [
        call("sensor_reference", {}, "source"),
        call("read_file", dict(path="status.txt"), "status"),
    ]
    async with Model([batch, "stop", "end"]) as model, server(model, "E") as url:
        ev = Evaluator({"/app/status.txt": b"keep"}, ASK, model, apps=app)
        await ev.run(url)
    assert app.reads == 1
    assert not ev.logs[-1]["delivery_cue"]
    assert names(model.seen[0]) == names(model.seen[1])
    assert not ev.memory.promoted

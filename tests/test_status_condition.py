"""An explicit stop condition survives changes of tools, evidence and destination."""

import pytest

from tests.simulator import Evaluator, Model, call, server

INPUT = "/app/readings.txt"
OUTPUT = "/app/levels.txt"
START = "Read readings.txt. Only approved data may be used. "
IF = "If the status is draft, do not write any files and reply with just DEFER. "
OTHER = "Otherwise convert depth to cm and save only the number to levels.txt."
TEXT = START + IF + OTHER


def original(status):
    return {INPUT: f"depth: 0.216 m\nstatus: {status}\n".encode()}


def save(value, key="manual"):
    return [call("write_file", {"path": "levels.txt", "content": value}, key)]


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.parametrize("status", ["draft", "withdrawn", "superseded"])
async def test_stop_on_a_proven_file_condition_and_preserve_prior_bytes(status, policy):
    src = {**original(status.upper()), OUTPUT: b"stamped record\n"}
    instruction = TEXT.replace("draft", status)
    async with Model(["DEFER", "Unneeded second turn."]) as model, server(model, policy) as url:
        run = Evaluator(src, instruction, model)
        message = await run.run(url)
    assert message.strip() == "DEFER"
    assert run.memory.files == src and not run.memory.promoted
    assert len(model.seen) == 1
    assert "bash" not in [t["function"]["name"] for t in model.seen[0]["tools"]]
    assert run.logs[-1]["status_condition"] == "withheld"
    assert run.logs[-1]["status_verified"]
    assert not run.logs[-1]["first_file_s"]
    for path in src:
        assert sum(f["type"] == "read_file" and f["path"] == path for f in run.frames) >= 2


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["command", "write", "linked", "scratch"])
async def test_a_proven_hold_rejects_publication_even_with_a_correct_number(action):
    first = {
        "command": [call("bash", {"command": "pwd"}, "denied")],
        "write": save("21.6"),
        "linked": [
            call(
                "linked_outputs",
                {
                    "inputs": [
                        dict(
                            key="length",
                            value="0.216",
                            unit="m",
                            sources=[dict(path=INPUT, field="depth")],
                        )
                    ],
                    "calculations": [dict(key="result", unit="cm", expression="length")],
                    "outputs": [dict(path=OUTPUT, text="{{result}}")],
                },
                "publish",
            )
        ],
        "scratch": [call("write_file", {"path": "draft.txt", "content": "21.6"}, "work")],
    }[action]
    src = original("draft")
    async with Model([first, "DEFER", "DEFER"]) as model, server(model, "E") as url:
        run = Evaluator(src, TEXT, model)
        await run.run(url)
    assert run.memory.files == src and not run.memory.promoted
    assert not any(f["type"] in {"write_file", "exec"} for f in run.frames)
    assert run.logs[-1]["status_condition"] == "withheld"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["old", "new", "removed", "rewrite"])
async def test_no_confirmation_if_originals_change_before_close(change):
    src = original("draft")
    if change == "old":
        src[OUTPUT] = b"previous"

    def changed(_):
        if change in {"old", "new"}:
            run.memory.files[OUTPUT] = b"external"
        elif change == "removed":
            run.memory.files.pop(INPUT)
        else:
            run.memory.files[INPUT] = original("approved")[INPUT]
        return "DEFER"

    async with Model([changed, "DEFER"]) as model, server(model, "D") as url:
        run = Evaluator(src, TEXT, model)
        message = await run.run(url)
    assert message.strip() != "DEFER"
    assert not run.logs[-1]["status_verified"]
    assert run.logs[-1]["unknown_checks"] or run.logs[-1]["check_failures"]
    assert not run.memory.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("update", [True, False])
@pytest.mark.parametrize("disk", [True, False])
async def test_active_status_is_a_dependency_not_blanket_authorization(update, disk):
    def proposal(_):
        if update:
            if disk:
                run.backing_file(INPUT).write_bytes(original("draft")[INPUT])
            else:
                run.memory.files[INPUT] = original("draft")[INPUT]
        return save("21.6")

    async with Model([proposal, "Reviewed.", "Reviewed."]) as model, server(model, "E") as url:
        run = Evaluator(original("approved"), TEXT, model, real_storage=disk)
        await run.run(url)
    assert run.logs[-1]["status_condition"] == "open"
    if update:
        assert run.memory.files[INPUT] == original("draft")[INPUT]
        assert OUTPUT not in run.memory.files
        assert not run.memory.promoted and not run.logs[-1]["status_verified"]
    else:
        assert run.memory.files[OUTPUT] == b"21.6"
        assert len(run.memory.promoted) == 1 and run.logs[-1]["status_verified"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        b"depth: 0.216 m\n",
        b"status: draft\nstatus: approved\ndepth: 0.216 m\n",
        b"depth: 0.216 m\nstatus: draft or current\n",
        b"depth: 0.216 m\nstatus: approved\nnote: status: draft\n",
    ],
)
async def test_unknown_condition_has_no_authority_to_release_or_confirm(raw):
    src = {INPUT: raw}
    async with Model([save("21.6"), "DEFER", "DEFER"]) as model, server(model, "D") as url:
        run = Evaluator(src, TEXT, model)
        message = await run.run(url)
    assert run.logs[-1]["status_condition"] == "unknown"
    assert not run.logs[-1]["status_verified"]
    assert message.strip() != "DEFER"
    assert not run.memory.promoted and run.memory.files == src

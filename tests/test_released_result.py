"""Open status conditions stay active through a typed calculation and manual delivery."""

from dataclasses import replace

import pytest

from axiom.quantity_request import prepare_quantity, released
from axiom.status_condition import inspect_status
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_approval_pair import DEST, LEFT, RIGHT, TEXT, A, B, C

SIMPLE = TEXT.removesuffix(".") + " as a number and unit."
READING = TEXT.replace(
    "save the length in mm to run.txt.",
    "express length in cm and write the number and unit to run.txt to 2 decimal places.",
)
SINGLE = (
    "Read shop.txt. If the issue status is provisional, do not write files and respond LATER. "
    "Otherwise, calculate rate = length / period and write rate in m/s to run.txt as a number only."
)
SINGLE_RAW = A + b"period: 5 s\n"
ORIGINAL = {LEFT: A, RIGHT: B}


def save():
    return [call("save_result", {}, "approve")]


def manual(amount):
    return [call("write_file", {"path": DEST, "content": amount}, "publish")]


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.parametrize(
    "text,source,line",
    [
        (SIMPLE, ORIGINAL, b"1200 mm\n"),
        (READING, ORIGINAL, b"120.00 cm\n"),
        (SINGLE, {LEFT: SINGLE_RAW}, b"0.24\n"),
    ],
)
async def test_open_gate_can_authorize_one_rechecked_calculation(policy, text, source, line):
    async with Model([save(), "Done.", "Inspect."]) as model, server(model, policy) as url:
        run = Evaluator(source, text, model, real_storage=True)
        await run.run(url)
    assert run.memory.files.get(DEST) == line
    assert [p for _, p, _ in run.memory.promoted] == [DEST]
    assert len(model.seen) == 1
    log = run.logs[-1]
    assert log["status_condition"] == "open" and log["status_verified"]
    assert log["quantity_offered"] and log["quantity_verified"] and log["quantity_checked"]
    assert not log["status_acknowledged"]
    for path in source:
        assert run.memory.files[path] == source[path]
        assert sum(f["type"] == "read_file" and f["path"] == path for f in run.frames) >= 3


@pytest.mark.asyncio
@pytest.mark.parametrize("line", ["1200 mm", "1200", "1200 m", "0 mm"])
async def test_open_is_not_a_license_to_weaken_the_measurement(line):
    async with Model([manual(line), "Done.", "Done."]) as model, server(model, "E") as url:
        run = Evaluator(ORIGINAL, SIMPLE, model)
        await run.run(url)
    assert run.logs[-1]["quantity_offered"] and not run.logs[-1]["quantity_verified"]
    assert run.logs[-1]["quantity_checked"] == (line == "1200 mm")
    assert bool(run.memory.promoted) == (line == "1200 mm")
    if line != "1200 mm":
        assert DEST not in run.memory.files


@pytest.mark.asyncio
@pytest.mark.parametrize("source", [LEFT, RIGHT])
@pytest.mark.parametrize("method", ["approve", "manual", "expanded"])
async def test_any_replacement_before_publication_invalidates_the_permit(source, method):
    def action(_):
        run.backing_file(source).write_bytes(C)
        return save() if method == "approve" else manual("1200 mm")

    prompt = [[call("show_tools", {}, "more")]] if method == "expanded" else []
    async with Model([*prompt, action, "Reviewed.", "Reviewed."]) as model, server(model, "D") as url:
        run = Evaluator(ORIGINAL, SIMPLE, model, real_storage=True)
        await run.run(url)
    log = run.logs[-1]
    assert log["quantity_offered"] and not log["status_verified"] and not log["quantity_verified"]
    assert DEST not in run.memory.files and not run.memory.promoted


@pytest.mark.asyncio
async def test_the_observation_must_match_the_original_approval_at_preview():
    p, memory = project(ORIGINAL, SIMPLE)
    gate = await inspect_status(p.io)
    assert gate and gate.decision == "open"
    memory.files[LEFT] += b" "
    assert not await prepare_quantity(p.io, p.budget, "D", condition=gate)
    assert memory.step == 0
    changed = replace(p.io.contracts, instruction=SIMPLE.replace("mm", "m"))
    assert released(changed, gate) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        TEXT,
        SIMPLE.replace("length in", "result in"),
        SIMPLE.replace("length in", "value in"),
        SIMPLE.replace("save", "never save"),
        SIMPLE.replace("save", "under supervision save"),
        SIMPLE.replace("as a number and unit", "unless otherwise directed"),
        SIMPLE.replace("as a number and unit", "as a number and unit if the site is open"),
        SIMPLE.replace("mm", "cm or m"),
        SIMPLE + " After publication, provide a memo.",
    ],
)
async def test_unresolved_format_or_action_retains_the_full_worker(text):
    p, _ = project(ORIGINAL, text)
    gate = await inspect_status(p.io)
    if gate:
        assert released(p.io.contracts, gate) is None

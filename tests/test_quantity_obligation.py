"""Independent final-line checks must survive expansion to ordinary tools."""

import pytest

from axiom.checks import State
from axiom.io import sha
from axiom.quantity_request import prepare_quantity
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

TASK = (
    "Use dynamo.txt. Compute output = amperage * voltage. "
    "Save output in W to reading.txt as a number and unit rounded to 2 decimal places."
)
SRC = "/app/dynamo.txt"
DST = "/app/reading.txt"
INPUT = {SRC: b"voltage: 48 V\namperage: 375 mA\n"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw,ok",
    [
        (b"18.00 W\n", True),
        (b"+18.00 W", True),
        (b"18.00 W\r\n", True),
        (b"18 W", False),
        (b"18.0 W", False),
        (b"18.000 W", False),
        (b"17.99 W", False),
        (b"0.00 W", False),
        (b"18.00 w", False),
        (b"18.00 kW", False),
        (b"18.00", False),
        (b"18.00  W", False),
        (b"18.00 W\n0", False),
        (b"18.00 W\n\n", False),
        (b"18.00 W ", False),
        (b"18.00 W\x00", False),
        (b"=18.00 W", False),
        (b"NaN W", False),
        (b"1.8e1 W", False),
        (b"0" * 1024 + b"18.00 W", False),
        (b"", False),
        (None, False),
        (b"\xff\xff", False),
    ],
)
async def test_reopened_plain_file_has_the_requested_amount_and_exact_precision(raw, ok):
    worker, mem = project(INPUT, TASK)
    proposal = await prepare_quantity(worker.io, worker.budget, "E")
    assert proposal and proposal.expected == b"18.00 W\n"
    check = proposal.verify(raw)
    assert check.state == (State.PASS if ok else State.FAIL)
    assert check.hard and check.outputs == (DST,) and SRC in check.evidence
    assert mem.step == 0 and not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("rev", ["same", "replaced", "missing"])
async def test_reopened_measurement_needs_the_identical_approved_source(rev):
    worker, _ = project(INPUT, TASK)
    q = await prepare_quantity(worker.io, worker.budget, "E")
    raw = {"same": INPUT[SRC], "replaced": INPUT[SRC] + b"\n", "missing": None}[rev]
    check = q.current(SRC, sha(raw))
    assert check.state == (State.PASS if rev == "same" else State.UNKNOWN)
    assert check.outputs == (DST,) and check.evidence == (SRC,)


def direct(content, key):
    return [call("write_file", {"path": "reading.txt", "content": content}, key)]


def expand():
    return [call("show_tools", {}, "inspect")]


@pytest.mark.asyncio
@pytest.mark.parametrize("write", ["wrong", "incorrect unit", "plan", "command", "first replaced"])
async def test_switching_tools_cannot_remove_a_proven_constraint(write):
    def alternative(request):
        if write == "command":
            return [call("bash", {"command": "pwd"}, "attempt")]
        if write == "first replaced":
            runner.memory.files[SRC] = INPUT[SRC].replace(b"48", b"35")
            return direct("18.00 W", "stale")
        if write == "plan":
            # Internally consistent at the wrong scale. The task fixes the equation.
            return [
                call(
                    "linked_outputs",
                    {
                        "inputs": [
                            dict(
                                key="i",
                                value="375",
                                unit="mA",
                                sources=[dict(path=SRC, field="amperage")],
                            ),
                            dict(
                                key="u", value="48", unit="V", sources=[dict(path=SRC, field="voltage")]
                            ),
                        ],
                        "calculations": [dict(key="out", unit="W", expression="i*u*2")],
                        "outputs": [dict(path=DST, text="{{out:fixed2}} W")],
                    },
                    "plan",
                )
            ]
        return direct("18.00 V" if write == "incorrect unit" else "0.00 W", "wrong")

    async with (
        Model([expand(), alternative, "Inspect.", "Unresolved.", "Hold."]) as m,
        server(m, "E") as url,
    ):
        runner = Evaluator(INPUT, TASK, m)
        await runner.run(url)
    assert "bash" not in [t["function"]["name"] for t in m.seen[1]["tools"]]
    assert DST not in runner.memory.files and not runner.memory.promoted
    assert not any(f["type"] == "exec" for f in runner.frames)
    assert runner.logs[-1]["quantity_response"] == "show_tools"
    assert not runner.logs[-1]["quantity_verified"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [False, True])
async def test_matching_manual_output_can_pass_but_cannot_outlive_a_late_edit(stale):
    def changed(request):
        if stale:
            runner.memory.files[SRC] = INPUT[SRC] + b"\n"
        return "Review complete."

    async with (
        Model([expand(), direct("18.00 W", "manual"), changed, "Unresolved."]) as m,
        server(m, "D") as url,
    ):
        runner = Evaluator(INPUT, TASK, m)
        await runner.run(url)
    assert runner.memory.files[DST] == b"18.00 W"
    assert len(runner.memory.promoted) == 1
    assert not runner.logs[-1]["quantity_verified"]
    assert runner.logs[-1]["quantity_checked"] is (not stale)
    assert (runner.logs[-1]["unknown_checks"] > 0) is stale


@pytest.mark.asyncio
async def test_repair_a_bad_number_without_ever_publishing_it():
    async with (
        Model([expand(), direct("0.00 W", "wrong"), direct("18.00 W\n", "repair"), "Done."]) as m,
        server(m, "C") as url,
    ):
        runner = Evaluator(INPUT, TASK, m, real_storage=True)
        await runner.run(url)
    assert [raw for _, path, raw in runner.memory.promoted if path == DST] == [b"18.00 W\n"]
    assert runner.logs[-1]["quantity_checked"]
    assert runner.logs[-1]["check_failures"] == runner.logs[-1]["unknown_checks"] == 0
    assert runner.memory.files[SRC] == INPUT[SRC]

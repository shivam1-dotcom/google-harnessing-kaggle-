"""Match arithmetic written in words without inferring unstated physical laws."""

import json
import random
from decimal import Decimal

import pytest

from axiom.quantity_request import prepare_quantity
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server


def task(method, output="Write only the number in cm to stroke.txt.", src="track.txt"):
    return f"Read {src}. {method}. {output}"


def data(raw=b"finish: 0.45 m\nstart: 75 mm\n"):
    return {"/app/track.txt": raw}


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.parametrize(
    "method,expected",
    [
        ("Subtract start from finish", "37.5"),
        ("Subtract finish from start", "-37.5"),
        ("Subtract start from finish and then divide the result by 2", "18.75"),
        ("Add start to finish", "52.5"),
        ("Add start and finish and divide by 2", "26.25"),
        ("Add finish and start, then multiply by 1.04", "54.6"),
        ("Calculate difference by subtracting start from finish", "37.5"),
        ("Evaluate path by adding start and finish", "52.5"),
        ("Compute path by adding finish to start and then multiplying by 1.2", "63"),
        ("Find gap by subtracting finish from start and dividing the result by 3", "-12.5"),
    ],
)
async def test_direction_and_sequence_are_explicit(method, expected, policy):
    job, mem = project(data(), task(method), policy)
    actual = await prepare_quantity(job.io, job.budget, policy)
    assert actual and actual.expected == f"{expected}\n".encode()
    assert "start" in actual.spec.formula and "finish" in actual.spec.formula
    assert set(actual.fields) == {"start", "finish"} and not mem.promoted
    assert json.loads(actual.preview())["expression"] == actual.spec.formula


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,unit,expected",
    [
        ("Multiply lift by effort", "kJ", "0.54"),
        ("Compute work by multiplying lift by effort", "kJ", "0.54"),
        ("Divide lift by duration", "m/s", "0.25"),
        ("Find rate by dividing lift by duration", "m/s", "0.25"),
        ("Multiply lift by effort and divide the result by duration", "W", "300"),
    ],
)
async def test_different_units_and_bound_scaling_field(method, unit, expected):
    facts = data(b"lift: 450 mm\neffort: 1.2 kN\nduration: 1.8 s\n")
    job, _ = project(facts, task(method, f"Report the number and unit in {unit} to work.txt."))
    q = await prepare_quantity(job.io, job.budget, "E")
    assert q and q.expected == f"{expected} {unit}\n".encode()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method",
    [
        "Do not subtract start from finish",
        "If approved, subtract start from finish",
        "Subtract start from finish if released",
        "Subtract start from finish or add them",
        "Subtract start and finish",
        "Subtract the start from the finish",
        "Subtract start from finish and divide by 0",
        "Subtract start from finish and divide by -3",
        "Subtract start from finish and divide by two",
        "Subtract start from finish and divide by fifty",
        "Subtract start from finish and divide by 0.00",
        "Subtract start from finish and divide by 1e4",
        "Subtract start from finish and divide by 2 mm",
        "Add start or finish",
        "Add start and finish, subtract allowance",
        "Add start and finish and divide by 3 and multiply by 4",
        "Divide start into finish",
        "Multiply start by finish by start",
        "Find the difference",
        "Calculate travel by subtracting start from finish or origin",
        "Calculate travel by subtract start from finish",
        "Subtracting start from finish",
    ],
)
async def test_partial_language_is_not_an_instruction_to_read(method):
    job, mem = project(data(), task(method))
    assert not await prepare_quantity(job.io, job.budget, "E")
    assert not mem.requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,raw",
    [
        ("Subtract start from finish", b"start: 1 m\nfinish: 10 s\n"),
        ("Subtract start from finish", b"start: 10 cm\nfinish: 20 mm\nstatus: draft\n"),
        ("Add start and finish", b"Start: 1 m\nfinish: 20 mm\n"),
        ("Subtract start from stop", b"start: 10 mm\nfinish: 7 cm\n"),
        ("Subtract start from finish", b"start: 10 mm\nstart: 9 mm\nfinish: 1 m\n"),
        ("Subtract start from finish and divide by length", b"start: 1 mm\nfinish: 8 mm\n"),
    ],
)
async def test_missing_ambiguous_or_incompatible_inputs_get_no_suggestion(method, raw):
    job, mem = project(data(raw), task(method))
    assert not await prepare_quantity(job.io, job.budget, "E")
    assert not mem.promoted


@pytest.mark.asyncio
async def test_register_choice_runs_through_reopened_calculation():
    source = {"/app/day.csv": b"asset,traction [N],speed [m/s]\nD1,650,12\nD01,420,11\n"}
    text = task(
        "For asset D01, compute power by multiplying traction by speed",
        "Save power in kW to value.txt as a number only rounded to 3 decimal places.",
        src="day.csv",
    )
    async with (
        Model([[call("save_result", {}, "allow")]]) as model,
        server(model, "D") as url,
    ):
        runner = Evaluator(source, text, model, real_storage=True)
        await runner.run(url)
    assert runner.logs[-1]["quantity_verified"]
    assert runner.logs[-1]["quantity_checked"]
    assert runner.memory.files["/app/value.txt"] == b"4.620\n"
    assert runner.memory.files["/app/day.csv"] == source["/app/day.csv"]


@pytest.mark.asyncio
async def test_randomized_signed_offsets_in_mixed_units_follow_the_stated_operand_order():
    rng = random.Random(614009)
    for _ in range(32):
        first_mm = rng.randrange(-5_000, 5_000)
        next_cm = rng.randrange(-500, 500)
        divisor = rng.choice((2, 4, 5, 10, 125))
        raw = f"q0: {first_mm} mm\nq1: {next_cm} cm\n".encode()
        instruction = task(f"Subtract q0 from q1, then divide by {divisor}")
        job, mem = project(data(raw), instruction)
        offer = await prepare_quantity(job.io, job.budget, "E")
        reference = (Decimal(next_cm) - Decimal(first_mm) / 10) / divisor
        assert offer and Decimal(offer.expected.decode()) == reference
        assert not mem.promoted

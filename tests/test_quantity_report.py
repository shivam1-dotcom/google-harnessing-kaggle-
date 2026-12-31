"""A report may be a source document or an explicit delivery instruction."""

import pytest

from axiom.quantity_request import prepare_quantity
from axiom.requirements import Contracts
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

PREFIX = "Read surge.txt. Calculate margin = burst - steady. "
LINE = "Report margin in MPa to result.txt as a number with its unit."
SRC = "/app/surge.txt"
DST = "/app/result.txt"
DATA = {SRC: b"steady: 228 kPa\nburst: 1.37 MPa\n"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sentence,expected",
    [
        (LINE, "1.142 MPa"),
        ("Report only the number in kPa to result.txt.", "1142"),
        ("Report the value in MPa to result.txt as a bare number", "1.142"),
        ("REPORT the number and unit in kPa to result.txt.", "1142 kPa"),
        ("Report the number in MPa to result.txt rounded to 2 decimal places.", "1.14"),
        ("Report the result in MPa to result.txt as a number and unit to 1 decimal place.", "1.1 MPa"),
    ],
)
async def test_report_to_a_file_has_the_same_checks_as_save(sentence, expected):
    worker, mem = project(DATA, PREFIX + sentence)
    c = worker.io.contracts
    assert set(c.outputs) == {DST} and c.outputs[DST].strength == "hard"
    assert c.sources == {SRC} and not c.ambiguous
    offer = await prepare_quantity(worker.io, worker.budget, "E")
    assert offer and offer.expected == (expected + "\n").encode()
    assert not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "The report margin in MPa to result.txt as a number only.",
        "Read the report margin in MPa to result.txt as a number only.",
        "In the report use result.txt.",
        "The report in result.txt has a number and unit.",
        "Report margin in MPa in result.txt as a number only.",
        "Report to result.txt as a number only.",
        "Report margin in MPa to result.txt.",
        "Report margin to result.txt.",
        "Report margin in MPa to result.txt if approved.",
        "Report margin in MPa to result.txt as a number only after checking.",
        "Report margin in MPa to result.txt as a number only or backup.txt.",
        "For example, report margin in MPa to result.txt as a number only.",
        "Could you report margin in MPa to result.txt as a number only?",
        "Never report margin in MPa to result.txt as a number only.",
        "Do not report the number in MPa to result.txt.",
        "Report only the number in MPa to surge.txt.",
        "Report the number in MPa to result.txt as a number and unit.",
    ],
)
async def test_noun_partial_instruction_or_wrong_location_grants_no_review(text):
    worker, mem = project(DATA, PREFIX + text)
    c = worker.io.contracts
    assert not c.outputs
    assert await prepare_quantity(worker.io, worker.budget, "D") is None
    assert not mem.requests


@pytest.mark.parametrize("ban", ["Never", "Do not", "Don't", "You must not", "You shall not"])
def test_a_contrary_statement_blocks_ordinary_writes_too(ban):
    c = Contracts.parse(PREFIX + LINE + " " + ban + " " + LINE.lower().replace("mpa", "MPa"), "/app")
    assert DST in c.denied
    with pytest.raises(ValueError):
        c.permit(DST)


@pytest.mark.asyncio
async def test_report_instruction_reaches_the_verified_file():
    async with (
        Model([[call("save_result", {}, "approve")]]) as model,
        server(model, "E") as url,
    ):
        runner = Evaluator(DATA, PREFIX + LINE, model, real_storage=True)
        await runner.run(url)
    assert runner.logs[-1]["quantity_verified"]
    assert runner.logs[-1]["quantity_checked"]
    assert runner.memory.files[DST] == b"1.142 MPa\n"
    assert runner.memory.files[SRC] == DATA[SRC]

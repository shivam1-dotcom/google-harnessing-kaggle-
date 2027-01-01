"""An explicit resource-use result is distinct from the verb 'use'."""

import pytest

from axiom.requirements import Contracts
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

BASE = "Read readings.txt. "
IN = "/app/readings.txt"
OUT = "/app/total.txt"
TEXT = "Write the combined energy use in J to total.txt as a bare number."
DATA = {IN: b"first: 480 J\nsecond: 160 J\n"}


@pytest.mark.parametrize("verb", ["Write", "Save", "Please write", "Please save"])
@pytest.mark.parametrize(
    "request_body",
    [
        "the combined energy use in J to total.txt as a bare number.",
        "daily gas use in m3 to total.txt as a number only.",
        "net fuel use in L to total.txt as a number and unit.",
        "the cooling water use in m3 to total.txt as a number with its unit.",
        "the mean resource use in kg to total.txt as a number only rounded to 2 decimal places.",
        "electricity use in kWh to total.txt as a bare number.",
    ],
)
def test_resource_quantity_is_a_hard_result(verb, request_body):
    c = Contracts.parse(BASE + verb + " " + request_body, "/app")
    assert set(c.outputs) == {OUT} and c.outputs[OUT].strength == "hard"
    assert c.sources == {IN} and c.permit(OUT) == OUT
    with pytest.raises(ValueError):
        c.permit(IN)


@pytest.mark.parametrize(
    "ban", ["Never", "Do not", "Please do not", "You must not", "Don't", "You shall not"]
)
def test_an_explicit_prohibition_survives_even_after_a_prior_delivery_order(ban):
    c = Contracts.parse(
        "Write total.txt. " + ban + " " + TEXT.lower().replace(" in j ", " in J "), "/app"
    )
    assert OUT in c.denied
    with pytest.raises(ValueError):
        c.permit(OUT, explicit_update=True)


@pytest.mark.parametrize(
    "phrase",
    [
        "Never write energy use to total.txt.",
        "Do not save the expected annual energy use in kWh to total.txt!",
        "Don't write peak steam use in unrecognized to total.txt as a bare number.",
    ],
)
def test_explicit_bans_do_not_require_a_known_unit_or_format(phrase):
    c = Contracts.parse("Save total.txt. " + phrase, "/app")
    assert OUT in c.denied
    with pytest.raises(ValueError):
        c.permit(OUT)


@pytest.mark.parametrize(
    "prior",
    [
        "Read total.txt.",
        "Use total.txt.",
        "The original values are in total.txt.",
        "Do not modify total.txt.",
    ],
)
def test_prior_source_or_ambiguous_mention_is_never_upgraded(prior):
    c = Contracts.parse(prior + " " + TEXT, "/app")
    assert OUT not in c.outputs and (OUT in c.sources or OUT in c.denied or OUT in c.ambiguous)


@pytest.mark.parametrize(
    "clause",
    [
        "Use total.txt.",
        "Write the result using total.txt.",
        "Save energy use from total.txt.",
        "Write the energy use in total.txt as a bare number.",
        "Write the energy use from meter.txt to total.txt as a bare number.",
        "For example, write the energy use in J to total.txt as a bare number.",
        "The energy use in total.txt is in joules.",
        "Write the report and use total.txt.",
        "Write the energy use in J to total.txt if approved.",
        "Write the energy use in J to total.txt as a bare number once released.",
        "Write the energy use in J to total.txt as a bare number or alternative.txt.",
        "Write the energy use in J to total.txt as a bare number?",
        "Use the label 'energy use in J to total.txt as a bare number'.",
        "Please read the energy use in J to total.txt as a bare number.",
        "Write the limit then use in J to total.txt as a bare number.",
        "Write and use in J to total.txt as a bare number.",
        "Write the energy use in unknown to total.txt as a bare number.",
        "Write the energy use in J to total.txt as a number only after approval.",
        "Write the energy use in J to total.txt.",
        "Save values to log.txt and use total.txt as a bare number.",
        "If approved, save the energy use in J to total.txt as a bare number.",
        "Write the energy use in J to total.txt as a bare number unless pending.",
        "Write the energy use in J to total.txt as a bare number using old.txt.",
        "Write the energy use in J to total.txt as a bare number and update it.",
        "Read the energy use in total.txt and prepare a memo.",
    ],
)
def test_no_inferred_target_for_unresolved_use_or_mixed_instructions(clause):
    assert OUT not in Contracts.parse(BASE + clause, "/app").outputs


@pytest.mark.asyncio
async def test_file_tools_and_staging_honor_the_same_resource_prohibition():
    p, m = project(DATA, BASE + "Never " + TEXT.lower().replace(" in j ", " in J "))
    with pytest.raises(ValueError):
        await p.io.command("pwd")
    assert not m.requests and not m.promoted


@pytest.mark.asyncio
async def test_readings_preserved_by_real_worker_and_destination_reopened():
    async with (
        Model(
            [
                [call("write_file", {"path": "total.txt", "content": "640\n"}, "draft")],
                "Saved.",
                "Done.",
            ]
        ) as model,
        server(model, "E", injected={"AXIOM_SOURCE_NOTE": "1"}) as url,
    ):
        run = Evaluator(DATA, BASE + TEXT, model, real_storage=True)
        await run.run(url)
    assert run.memory.files[IN] == DATA[IN]
    assert run.memory.files.get(OUT) == b"640\n"
    assert ("read", OUT) in run.memory.requests
    assert run.logs[-1]["source_context"] and run.logs[-1]["unknown_checks"] == 0

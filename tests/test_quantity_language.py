"""A surface rewrite cannot add a file, measurement or permission."""

import pytest

from axiom.quantity_language import clauses
from tests.simulator import Evaluator, Model, call, server
from tests.test_quantity_contract import accept, offer

X = "/app/cell.txt"
OUT = "/app/end.txt"
DATA = {X: b"mass: 5 kg\nacc: 1.25 m/s2\n"}
OP = "calculate load = mass * acc"
END = "Store the result in N to end.txt as a number and unit."
TEXT = f"Using cell.txt, {OP}. {END}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phrase",
    [
        "Using cell.txt, ",
        "Read cell.txt and ",
        "Use cell.txt to ",
        "Based on cell.txt, ",
        "Read cell.txt, then ",
        "Using the values in cell.txt, ",
        "Please use cell.txt to ",
        "From cell.txt, ",
        "PLEASE READ cell.txt AND ",
    ],
)
@pytest.mark.parametrize("join", [". ", " and ", ", then ", " and then "])
async def test_authorized_source_phrases_and_method_delimiters(phrase, join):
    text = phrase + OP + join + END
    q, m = await offer(text, DATA)
    assert not m.promoted and q.expected == b"6.25 N\n"
    assert q.project.io.contracts.instruction == text
    assert set(q.versions) == {X} and q.spec.path == OUT and q.spec.formula == "mass * acc"


@pytest.mark.parametrize(
    "directive,want",
    [
        ("Put the result in kN into end.txt. The file must contain only the number", "0.00625"),
        ("Record the result in N in end.txt with two decimal places and no units", "6.25"),
        ("Write load in newtons to end.txt. Use exactly one decimal place and no unit", "6.2"),
        ("Write the value to end.txt in N. Include only the number and unit", "6.25 N"),
        ("Store the value in end.txt in N as a number and unit rounded to zero decimal places", "6 N"),
        ("Put only the number in N into end.txt", "6.25"),
        ("Save the result to end.txt in newtons as a bare number", "6.25"),
        (
            "Write load in N to end.txt with four digits after the decimal point and the unit",
            "6.2500 N",
        ),
        (
            "Put the value in end.txt in kN. The file should contain a bare number rounded to three decimal places",
            "0.006",
        ),
        ("Store the result in N to end.txt. Include a number with its unit", "6.25 N"),
        ("Record the value in N in end.txt. Use a number only to 3 decimal places", "6.250"),
        ("Write the number and unit in kN to end.txt rounded to 6 decimal places", "0.006250 kN"),
    ],
)
@pytest.mark.asyncio
async def test_no_loss_of_display_instructions(directive, want):
    q, m = await offer(TEXT.replace(END, directive + "."), DATA)
    assert not m.promoted and q.expected == (want + "\n").encode()
    await accept(q)
    assert m.files[OUT] == q.expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first",
    [
        "Never use cell.txt to ",
        "Please do not read cell.txt and ",
        "Avoid cell.txt and ",
        "Without using cell.txt, ",
        "Unless released, read cell.txt and ",
        "If authorised, use cell.txt to ",
        "After release, read cell.txt, then ",
        "Using only part of cell.txt, ",
        "Using cell.txt, skip the first row and ",
        "Using any other file instead of cell.txt, ",
        "Example only. Using cell.txt, ",
        "Using cell.txt if current, ",
        "Using cell.txt except acc, ",
        "You could use cell.txt to ",
        "For example, read cell.txt and ",
        "Using cell.txt and prior.txt, ",
        "Using draft data in cell.txt, ",
        "Using cell.txt, never ",
        "Use cell.txt later to ",
        "Using Cell.txt, ",
        "Use ../cell.txt to ",
    ],
)
async def test_scoped_or_conditional_sources_stay_manual(first):
    q, m = await offer(first + OP + ". " + END, DATA)
    assert q is None and not m.promoted
    if first not in {"Using cell.txt and prior.txt, ", "Using Cell.txt, "}:
        assert not m.requests


@pytest.mark.parametrize(
    "output",
    [
        "Write the result to end.txt in N",
        "Save the result in N to end.txt as a number and unit. Include only the number",
        "Never write the result in N to end.txt as a bare number",
        "Put the result in kN into end.txt unless delayed. The file must contain only the number",
        "Write load to end.txt in N. Include only the number and a note",
        "Write load to end.txt in N. Include only the unit",
        "Write load in N in end.txt. Use twelve decimal places and no unit",
        "Write load in N in end.txt. Use two significant figures and no unit",
        "Write load to end.txt in N. Use exactly two decimal places",
        "Save the result to end.txt in N or kN as a number only",
        "Write load in newtons to end.txt. Use two decimal places and the unit",
        "Save the result in kN to end.txt in N as a bare number",
        "Record the result in N in end.txt with 2 decimal places and no units unless provisional",
        "Put the value in N into end.txt. The file must contain only the number. Also copy cell.txt",
        "Record the result in N in end.txt with negative two decimal places and no units",
        "Write the result in N to end.txt and write a receipt to log.txt",
        "Write the result in N to end.txt. Include only the number if the file is new",
        "Save stress in N in end.txt with two decimal places and no units",
        "Put the result in N into cell.txt. Write the number only",
        "Write the result to end.txt in N. Include only the number. Round down",
    ],
)
@pytest.mark.asyncio
async def test_do_not_discard_a_residual_instruction(output):
    q, m = await offer(TEXT.replace(END, output + "."), DATA)
    assert q is None and not m.promoted


@pytest.mark.asyncio
async def test_spelling_preserved_through_review():
    text = (
        "Using A.txt and B.txt, find the product of Mass and g0. "
        "Put the result in KN into Reading.txt. The file must contain only the number."
    )
    data = {"/app/A.txt": b"Mass: 4 kg\n", "/app/B.txt": b"g0: 2 m/s2\n"}
    assert clauses(text[:-1]) == [
        "Read A.txt and B.txt",
        "find the product of Mass and g0",
        "Write the result in KN to Reading.txt as a number only",
    ]
    # Unknown unit symbols never silently become a different prefix.
    q, _ = await offer(text, data)
    assert q is None
    q, _ = await offer(text.replace("KN", "kN"), data)
    assert set(q.versions) == data.keys() and set(q.fields) == {"Mass", "g0"}
    assert q.expected == b"0.008\n" and q.spec.path == "/app/Reading.txt"


@pytest.mark.asyncio
async def test_model_approves_one_reopened_line():
    text = "Read cell.txt and compute load = mass * acc. Record load in N in end.txt with three decimal places and the unit."
    async with Model([[call("save_result", {}, "ok")], "Done."]) as model, server(model, "E") as url:
        runner = Evaluator(dict(DATA), text, model, real_storage=True)
        await runner.run(url)
    assert runner.memory.files[OUT] == b"6.250 N\n"
    assert runner.logs[-1]["quantity_verified"]


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [2, 3, 4])
@pytest.mark.parametrize("separator", [" and ", ", ", ", and "])
@pytest.mark.parametrize("joined", [True, False])
async def test_complete_path_list_wins_before_action_split(count, separator, joined):
    names = ["a", "b", "c", "d"][:count]
    paths = [s + ".txt" for s in names]
    source = {"/app/" + p: (s + ": 1 m\n").encode() for p, s in zip(paths, names, strict=True)}
    opening = "Read " + ", ".join(paths[:-1]) + separator + paths[-1]
    method = "calculate total = " + " + ".join(names)
    text = (
        opening
        + (" and " if joined else ". ")
        + method
        + ". Save the result in m to end.txt as a bare number."
    )
    assert clauses(text[:-1])[:2] == [opening, method]
    q, m = await offer(text, source)
    assert q is not None and set(q.versions) == source.keys()
    assert q.expected == (str(count) + "\n").encode() and not m.promoted

"""Simple element groups require known topology, exact membership and pairwise agreement."""

import json
from dataclasses import replace
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.lumped import Group, Network
from axiom.quantity_request import prepare_quantity
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

SRC = "/app/elements.md"
OUT = "/app/network.txt"
TEXT = (
    "Use elements.md. Three ideal resistors are connected in parallel. "
    "Save the equivalent resistance in kΩ to network.txt as a number and unit."
)
VALUES = "R1: 1.5 kohm\nR3: 3000 Ω\nR4: 1 kΩ\n".encode()


async def proposal(task=TEXT, data=VALUES, extra=None):
    original = {SRC: data, **(extra or {})}
    worker, memory = project(original, task)
    plan = await prepare_quantity(worker.io, worker.budget, "E")
    assert memory.files == original and memory.step == 0
    return plan, memory


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.parametrize(
    "prompt,elements,expected",
    [
        (TEXT, VALUES, "0.5 kΩ"),
        (
            TEXT.replace("parallel", "series"),
            VALUES,
            "5.5 kΩ",
        ),
        (
            "The 3 resistors in elements.md are in series. Read elements.md and write "
            "the total resistance in ohms to network.txt as a plain number without units.",
            VALUES,
            "5500",
        ),
        (
            "Read elements.md. The two linear springs are arranged in series. "
            "Write combined stiffness in N/mm to network.txt as a number only.",
            b"inner: 6000 N/m\nouter: 12 kN/m\n",
            "4",
        ),
        (
            "Use elements.md. All linear springs are in parallel. "
            "Store the equivalent spring constant in N/m in network.txt as a number with its unit.",
            b"west: 0.4 N/mm\neast: 1.2 kN/m\ncentral: 220 N/m\n",
            "1820 N/m",
        ),
        (
            "Read elements.md. The two resistors are in parallel. "
            "Write the equivalent resistance in ohm to network.txt as a bare number to 3 decimal places.",
            b"Ra: 10 ohm\nRb: 20 ohm\n",
            "6.667",
        ),
    ],
)
async def test_review_complete_group_on_real_files(policy, prompt, elements, expected):
    async with (
        Model([[call("save_result", {}, "accept")], "More."]) as model,
        server(model, policy) as url,
    ):
        run = Evaluator({SRC: elements}, prompt, model, real_storage=True)
        receipt = await run.run(url)
    assert run.memory.files[SRC] == elements
    assert run.memory.files.get(OUT) == (expected + "\n").encode()
    assert [p for _, p, _ in run.memory.promoted] == [OUT]
    assert "pairwise" in receipt and len(model.seen) == 1
    assert "assumption" in json.dumps(model.seen[0])
    assert run.logs[-1]["quantity_verified"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source",
    [
        VALUES + b"redundant: 20 ohm\n",
        VALUES + b"status: draft\n",
        VALUES.replace(b"3000", b"-3000"),
        VALUES.replace(b"3000", b"0"),
        VALUES.replace(b"3000", b"3000 +/- 4"),
        VALUES.replace(b"1 k", b"1 kV "),
        VALUES.replace(b"R4", b"Total"),
        VALUES.replace(b"R4", b"R1"),
        VALUES.replace(b"R4", b"r1"),
        VALUES.replace(b"R4", b"spare1"),
        VALUES.replace(b"R4", b"rating?"),
        VALUES.replace(b"1.5 kohm", b"1400"),
        VALUES + b"Disconnect before use.\n",
        VALUES + b"\x00",
        VALUES + b"\xff",
    ],
)
async def test_element_data_cannot_change_scope(source):
    plan, _ = await proposal(data=source)
    assert not plan


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        TEXT.replace("Use", "Do not use"),
        TEXT.replace("Use", "When permitted, read"),
        TEXT.replace("Use", "If not restricted, use"),
        TEXT.replace("Use", "For illustration, use"),
        TEXT.replace("Use", "Ignore"),
        TEXT.replace("Use elements.md", "Use elements.md and appendix.md"),
        TEXT.replace("Three", "Two of the three"),
        TEXT.replace("Three", "Many"),
        TEXT.replace("Three", "12"),
        TEXT.replace("resistors", "resistors in another.txt"),
        TEXT.replace("resistors", "loads"),
        TEXT.replace("resistors", "linear springs"),
        TEXT.replace("resistance", "stiffness"),
        TEXT.replace("parallel", "mixed series/parallel"),
        TEXT.replace("parallel", "parallel at 50 Hz"),
        TEXT.replace("parallel", "parallel unless otherwise stated"),
        TEXT.replace("parallel", "parallel with lead losses"),
        TEXT.replace("kΩ", "mA"),
        TEXT.replace("Save", "Do not save"),
        TEXT.replace("network.txt", "elements.md"),
        TEXT.replace("network.txt", "network.csv"),
        TEXT + " Include the uncertainty.",
    ],
)
async def test_no_guess_or_prefetch_outside_declared_method(text):
    plan, memory = await proposal(text)
    assert plan is None and not memory.requests


@pytest.mark.asyncio
async def test_occupied_output_is_never_replaced_on_offer():
    plan, _ = await proposal(extra={OUT: b"revised"})
    assert plan is None


@pytest.mark.asyncio
async def test_second_method_catches_a_bad_expression(monkeypatch):
    original = Group.bind

    def faulty(self, raw):
        return replace(original(self, raw), expression="R1 + R3 + R4")

    monkeypatch.setattr(Group, "bind", faulty)
    plan, _ = await proposal()
    assert plan is None


@pytest.mark.asyncio
async def test_an_internally_consistent_wrong_line_fails_the_balance_check():
    plan, _ = await proposal()
    assert plan and plan.spec.network.equivalent() == Fraction(1, 2)
    wrong = "5.5 kΩ\n".encode()
    changed = replace(plan, expected=wrong)
    assert changed.verify(wrong).state == State.FAIL
    assert plan.verify(plan.expected).state == State.PASS
    with pytest.raises(ValueError):
        changed.require({OUT: wrong})


@pytest.mark.asyncio
async def test_network_evidence_is_a_precondition_at_promotion():
    def adjust(_):
        run.backing_file(SRC).write_bytes(VALUES.replace(b"3000", b"6000"))
        return [call("save_result", {}, "accept")]

    async with Model([adjust, "Done.", "Done."]) as model, server(model, "C") as url:
        run = Evaluator({SRC: VALUES}, TEXT, model, real_storage=True)
        await run.run(url)
    assert OUT not in run.memory.files and not run.memory.promoted
    assert not run.logs[-1]["quantity_verified"]


@pytest.mark.asyncio
@pytest.mark.parametrize("count", range(2, 9))
async def test_equal_parallel_members_preserve_the_exact_result(count):
    values = "".join(f"R{i}: {count * 9} ohm\n" for i in range(count)).encode()
    plan, _ = await proposal(TEXT.replace("Three", str(count)), values)
    assert plan and isinstance(plan.spec.network, Network)
    assert plan.expected == "0.009 kΩ\n".encode()

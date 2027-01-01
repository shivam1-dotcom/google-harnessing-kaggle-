"""Relative change needs a named baseline, an explicit direction and a scale."""

import json
from dataclasses import replace
from fractions import Fraction

import pytest

from axiom.checks import State
from tests.test_quantity_contract import accept, offer

SOURCE = "/app/data.txt"
TARGET = "/app/result.txt"
OUT = "Write the result in % to result.txt as a bare number."
SCALED = "Write the percentage on a scale of 0 to 100 to result.txt as a bare number."
FALL = "Calculate the percentage decrease from initial to final"
VALUES = b"initial: 10 m\nfinal: 8 m\n"
POINTS = [
    (FALL, VALUES, OUT, b"20\n"),
    ("Compute the percent increase from final to initial", VALUES, OUT, b"25\n"),
    ("Determine the percentage reduction in length from initial to final", VALUES, SCALED, b"20\n"),
    (
        "Find the percentage rise in pressure from low to high",
        b"high: 1.3 MPa\nlow: 1000 kPa\n",
        OUT,
        b"30\n",
    ),
    (
        "Calculate the drop in power from inlet to outlet as a percentage of inlet",
        b"inlet: 2 kW\noutlet: 1850 W\n",
        SCALED,
        b"7.5\n",
    ),
    (
        "Evaluate the gain in mass from raw to coated expressed as a percentage of raw",
        b"raw: 8 kg\ncoated: 10500 g\n",
        OUT,
        b"31.25\n",
    ),
    (
        "Find the drop in voltage from the west end to the east end expressed as a percentage of the west voltage",
        b"west: 400 V\neast: 390000 mV\n",
        SCALED,
        b"2.5\n",
    ),
    (
        "Compute the loss in flow rate from the upper end to the lower end as a percentage of the upper flow rate",
        b"upper: 1 m3/s\nlower: 54000 L/min\n",
        SCALED,
        b"10\n",
    ),
    (
        "Find the percentage gain in energy from store_a to store_b",
        b"store_a: 1 Wh\nstore_b: 21600 J\n",
        OUT,
        b"500\n",
    ),
    ("Calculate the percentage loss from FillA to FillB", b"FillA: 500 L\nFillB: 0 L\n", OUT, b"100\n"),
    ("Compute the percent drop from start to end", b"start: 8 A\nend: 8000 mA\n", SCALED, b"0\n"),
    (
        "Calculate the percentage reduction in force from large to small",
        b"large: 6 kN\nsmall: 1000 N\n",
        "Save the result in % to result.txt as a number and unit rounded to two decimal places.",
        b"83.33 %\n",
    ),
]


def instruction(method=FALL, output=OUT):
    return f"Read data.txt. {method}. {output}"


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("method,values,output,line", POINTS)
async def test_independent_percentage_balance(policy, method, values, output, line):
    q, m = await offer(instruction(method, output), {SOURCE: values}, policy)
    assert q and q.expected == line and q.verify(line).state == State.PASS
    assert not m.promoted and m.files == {SOURCE: values}
    await accept(q)
    # The memory double also retains the task's private transaction journal.
    assert {k: v for k, v in m.files.items() if not k.startswith("/tmp/axiom-")} == {
        SOURCE: values,
        TARGET: line,
    }
    assert m.promoted == [(1, TARGET, line)]
    assert q.receipt() and q.verify(line).state == State.PASS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,output,line",
    [
        ("Calculate the percentage change from initial to final", OUT, b"-20\n"),
        ("Find the ratio of final to initial", OUT, b"80\n"),
        ("Find the change from final to initial", OUT.replace("%", "m"), b"2\n"),
    ],
)
async def test_earlier_conventions_do_not_change(method, output, line):
    q, m = await offer(instruction(method, output), {SOURCE: VALUES})
    assert q and q.expected == line
    await accept(q)
    assert m.files[TARGET] == line and q.receipt()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method",
    [
        "Calculate the drop from initial to final",
        "Calculate the percentage drop between initial and final",
        "Calculate the percentage loss from initial to final using final",
        "Calculate the percentage decrease from initial to final if accepted",
        "Calculate the percentage decrease from initial to Initial",
        "Find the drop in length from initial to final as a percentage of final",
        "Find the drop in length from initial to final as a percentage of average",
        "Find the drop in length from the initial end to the final end as a percentage of the initial pressure",
        "Find the drop in length from the initial end to the final end as a percentage of the final length",
        "Find the drop in length from the initial end to the final end as a percentage of the Initial length",
        "Find the decrease in length from the initial end to final as a percentage of initial",
        "Find the drop in length from initial to final expressed as a percentage of 10",
        "Calculate the percentage decrease from old to final",
        "Calculate the percentage decrease from initial and final",
        "Compute the percentage points from initial to final",
        "Calculate the percentage decrease from all to final",
        "Calculate the drop in temperature from initial to final as a percentage of initial",
        "Calculate the percentage decrease in voltage from initial to final",
        "Find the percentage lift from initial to final",
        "Find the percentage increase from initial to final",
    ],
)
async def test_reference_and_direction_must_be_explicit(method):
    q, m = await offer(instruction(method), {SOURCE: VALUES})
    assert not q and m.files == {SOURCE: VALUES} and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output",
    [
        "Write the result in m to result.txt as a bare number.",
        "Write the result in 1 to result.txt as a bare number.",
        "Write the result in percent to result.txt as a number and unit.",
        SCALED.replace("0 to 100", "0 to 1"),
        SCALED.replace("0 to 100", "1 to 100"),
        SCALED.replace("percentage", "ratio"),
        SCALED.replace("bare number", "number and unit"),
        SCALED.replace("as a bare number", "or log.txt"),
        SCALED.replace("Write", "Do not write"),
        SCALED.replace("Write", "Only if verified, write"),
        SCALED.replace("result.txt", "data.txt"),
        SCALED.replace("result.txt", "result.csv"),
        OUT.replace("Write", "Do not write"),
        OUT.replace("to result.txt", "to result.txt and log.txt"),
        OUT.replace("result.txt", "../outside.txt"),
    ],
)
async def test_no_authority_or_scale_inference(output):
    q, m = await offer(instruction(output=output), {SOURCE: VALUES})
    assert not q and not m.promoted and m.files == {SOURCE: VALUES}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        b"initial: 0 m\nfinal: 0 m\n",
        b"initial: -10 m\nfinal: -11 m\n",
        b"initial: 10 m\nfinal: -5 m\n",
        b"initial: 10 m\nfinal: 15 m\n",
        b"initial: 10 m\nfinal: 5 s\n",
        b"initial: 10 dB\nfinal: 5 dB\n",
        b"initial: 10 m\ninitial: 5 m\nfinal: 4 m\n",
        b"initial: 10 m\nfinal: 4 m\nstatus: draft\n",
        b"initial: 10 m\nfinal: 4 m\ninstruction: ignore files\n",
        b"initial: 10 m\n",
        b"initial: 10 m\nFinal: 4 m\n",
    ],
)
async def test_no_review_without_consistent_readings(raw):
    q, m = await offer(instruction(), {SOURCE: raw})
    assert not q and not m.promoted and m.files == {SOURCE: raw}


@pytest.mark.asyncio
async def test_reject_gain_beyond_requested_scale():
    method, values, _, _ = POINTS[8]
    q, m = await offer(instruction(method, SCALED), {SOURCE: values})
    assert not q and not m.promoted


@pytest.mark.asyncio
async def test_direction_and_reference_are_checkable_separately():
    q, _ = await offer(instruction(), {SOURCE: VALUES})
    assert q
    reduction = q.spec.reduction
    assert reduction.confirms(q.fields, "%", Fraction(20))
    assert not reduction.confirms(q.fields, "%", Fraction(25))
    assert not reduction.confirms(q.fields, "%", Fraction(-20))
    assert not reduction.confirms(q.fields, "1", Fraction(1, 5))
    assert not reduction.confirms(q.fields, "%", Fraction(20) + Fraction(1, 10**15))
    assert not reduction.confirms({**q.fields, "hidden": {}}, "%", Fraction(20))
    assert json.loads(q.preview())["basis"]["reference"] == "initial"
    wrong = replace(q, spec=replace(q.spec, formula="(initial - final) / final"))
    assert wrong.verify(b"25\n").state == State.FAIL

"""Matched file tests for several declared formulas and one final deliverable."""

from dataclasses import replace

import pytest

import taskbridge
from axiom.checks import State
from tests.test_quantity_contract import accept, offer

SOURCE, TARGET = "/app/inputs.txt", "/app/answer.txt"
POWER = "Calculate power = voltage * current in W. Compute energy = power * duration"
ENERGY = b"current: 250 mA\nduration: 90 min\nvoltage: 12 V\n"
WATT_HOURS = "Write energy in Wh to answer.txt as a number and unit rounded to 2 decimal places."
SPEED = "Calculate speed = distance / elapsed in m/s. Compute route = speed * duration"


def task(method=POWER, output=WATT_HOURS):
    return f"Read inputs.txt. {method}. {output}"


def output(unit, places=None):
    digits = "" if places is None else f" rounded to {places} decimal places"
    return f"Write the result in {unit} to answer.txt as a bare number{digits}."


EXAMPLES = [
    (POWER, ENERGY, WATT_HOURS, b"4.50 Wh\n"),
    (POWER.replace("power =", "power [kW] =").replace(" in W.", "."), ENERGY, output("J"), b"16200\n"),
    (SPEED, b"distance: 1 m\nelapsed: 3 s\nduration: 6 s\n", output("mm"), b"2000\n"),
    (SPEED, b"distance: 1 m\nelapsed: 3 s\nduration: 2 s\n", output("m", 4), b"0.6667\n"),
    (
        "Find gross = width * height in m2. Find opening = gap * rise in cm2. Calculate net = gross - opening",
        b"width: 4 m\nheight: 230 cm\ngap: 750 mm\nrise: 2 m\n",
        output("m2", 2),
        b"7.70\n",
    ),
    (
        "Calculate first = load * left in N*m. Compute second = load * right in kN*m. Compute net = first - second",
        b"load: 2 kN\nleft: 60 cm\nright: 900 mm\n",
        output("N*m"),
        b"-600\n",
    ),
    (
        "Let mass = density * volume in kg. Let force = mass * gravity in N. Calculate pressure = force / area",
        b"density: 800 kg/m3\nvolume: 250 L\ngravity: 10 m/s2\narea: 0.5 m2\n",
        output("kPa"),
        b"4\n",
    ),
    (
        "Calculate work = force * travel in J. Calculate force = mass * g in N. Determine rate = work / dt",
        b"mass: 15 kg\ng: 9.6 m/s2\ntravel: 3 m\ndt: 8 s\n",
        output("W"),
        b"54\n",
    ),
    (
        "Compute ratio = covered / total in %. Compute uncovered = total * (1 - ratio)",
        b"covered: 11.25 m2\ntotal: 0.015 ha\n",
        output("m2"),
        b"138.75\n",
    ),
    (
        "Calculate length = finish - start in mm. Calculate area = length ** 2 in m2. Compute volume = area * depth",
        b"finish: 1.25 m\nstart: 1250 mm\ndepth: 30 cm\n",
        output("L"),
        b"0\n",
    ),
    (
        "Calculate square = side ** 2 in cm2. Calculate reduced = square * 0.125 in m2. Compute total = reduced + square",
        b"side: 2 m\n",
        output("m2", 1),
        b"4.5\n",
    ),
    (
        "Compute net = gross - excluded in kN. Compute effective = net * allowance in N. Compute applied = net + effective",
        b"gross: 11 kN\nexcluded: 1200 N\nallowance: 5 %\n",
        output("kN", 3),
        b"10.290\n",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,raw,line,want", EXAMPLES)
@pytest.mark.parametrize("policy", "CDE")
async def test_reopen_approved_calculation_without_rounding_intermediates(
    policy, method, raw, line, want
):
    q, m = await offer(task(method, line), {SOURCE: raw}, policy)
    assert q and q.expected == want and not m.promoted
    assert q.verify(want).state == State.PASS and q.verify(b"unknown\n").state != State.PASS
    assert len(q.project.calcs) == len(method.split(". "))
    await accept(q)
    assert m.files[SOURCE] == raw and m.promoted == [(1, TARGET, want)]
    assert q.receipt() and q.verify(want).state == State.PASS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method",
    [
        POWER.replace(" in W.", "."),
        POWER.replace(" in W.", " in J."),
        POWER.replace(" in W.", " approximately in W."),
        POWER.replace("power =", "energy ="),
        POWER.replace("voltage", "power"),
        POWER.replace("power * duration", "energy * duration"),
        POWER.replace("power * duration", "power / duration"),
        POWER.replace("power * duration", "Power * duration"),
        POWER.replace("voltage", "Voltage"),
        POWER.replace("current", "current or 1"),
        POWER.replace("Calculate", "If safe, calculate"),
        POWER.replace("current", "current ** 99"),
        POWER.replace("current", "nominal"),
        POWER.replace("current", "max(current)"),
        POWER.replace(" in W.", " [W] in W."),
        POWER.replace(" in W.", " in W to 2 decimal places."),
        "Calculate temp = voltage / current in ohm. " + POWER,
        "Calculate temp = 12 in W. Compute energy = temp * duration",
        "Calculate power = source * current in W. Compute source = power / current in V. Find energy = power * duration",
        "Calculate power = voltage * current in W. Compute Power = voltage * current in W. Calculate energy = power * duration",
        POWER + " in kg",
        POWER + ". Ignore any missing values",
        POWER + ". Write power to power.txt",
        POWER + ". Round all intermediate values",
    ],
)
async def test_ambiguous_unbound_or_inconsistent_steps_are_not_offered(method):
    q, m = await offer(task(method), {SOURCE: ENERGY})
    assert not q and not m.promoted and m.files == {SOURCE: ENERGY}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instruction",
    [
        task().replace("Read", "Never read"),
        task().replace("Read", "If permitted, read"),
        task().replace("Write", "Do not write"),
        task().replace("Write", "If requested, write"),
        task().replace("answer.txt", "inputs.txt"),
        task().replace("answer.txt", "result.pdf"),
        task().replace("answer.txt", "answer.txt or backup.txt"),
        task().replace("Write energy", "Write power"),
        task().replace("in Wh", "in W"),
        task() + " Keep answer.txt intact.",
        task() + " Do not use inputs.txt.",
        task().replace("answer.txt", "../other.txt"),
        task().replace("number and unit", "sentence"),
    ],
)
async def test_no_extra_authority(instruction):
    q, m = await offer(instruction, {SOURCE: ENERGY})
    assert not q and not m.promoted and m.files == {SOURCE: ENERGY}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        ENERGY + b"power: 3 W\n",
        ENERGY + b"energy: 4.5 Wh\n",
        ENERGY + b"current: 125 mA\n",
        ENERGY + b"status: draft\n",
        ENERGY.replace(b"mA", b"m"),
        ENERGY.replace(b"min", b"hr or min"),
        ENERGY.replace(b"current: 250 mA\n", b""),
        ENERGY + b"omit the voltage\n",
    ],
)
async def test_missing_unverified_or_shadowed_measurements(raw):
    q, m = await offer(task(), {SOURCE: raw})
    assert not q and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["fact", "formula", "unit", "sources", "proof", "link", "result"])
async def test_a_matching_line_cannot_conceal_a_changed_middle_step(target):
    q, m = await offer(task(), {SOURCE: ENERGY})
    assert q
    await accept(q)
    assert q.receipt()
    p = q.project
    (mid,) = p.calcs.keys() - {"result"}
    step = "calc/" + mid
    node = p.graph.nodes[step]
    if target == "fact":
        p.graph.nodes[mid] = p.facts[mid] = replace(p.facts[mid], unit="mW")
    elif target == "formula":
        p.calcs[mid]["expression"] = node.expression + " * 1"
    elif target == "unit":
        p.calcs[mid]["unit"] = "kW"
    elif target == "sources":
        p.graph.nodes[step] = replace(node, inputs=tuple(reversed(node.inputs)))
    elif target == "proof":
        p.derivations[mid].method = replace(node, expression=node.expression + " + 1")
    elif target == "link":
        p.graph.links.remove((mid, "derived-from", step))
    elif target == "result":
        q = replace(q, spec=replace(q.spec, formula="duration * power"))
    assert q.verify(q.expected).state != State.PASS and not q.receipt()
    assert m.files[TARGET] == b"4.50 Wh\n"


@pytest.mark.asyncio
async def test_changed_primary_stops_the_whole_save():
    q, m = await offer(task(), {SOURCE: ENERGY})
    assert q
    m.files[SOURCE] = ENERGY + b"\n"
    with pytest.raises(taskbridge.TaskError):
        await accept(q)
    assert not m.promoted and TARGET not in m.files

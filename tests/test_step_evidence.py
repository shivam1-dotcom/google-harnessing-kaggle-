"""Graph structure, row selection and exact arithmetic in a reviewed derivation."""

import json
import random
from dataclasses import replace
from fractions import Fraction

import pytest

from axiom import calculation_steps
from axiom.checks import State
from tests.test_calculation_steps import ENERGY, POWER, SOURCE, SPEED, TARGET, WATT_HOURS, output, task
from tests.test_quantity_contract import accept, offer

RIG = "/app/rig.csv"
HEADER = "tag,voltage [V],current [mA],duration [min],revision,status,supersedes\n"
OLD = "M-2,10,100,10,A,approved,\n"
NEW = "M-2,12,250,90,B,current,A\n"
DECOY = "M-02,24,125,90,C,current,\n"
DRAFT = "M-2,20,12,60,C,draft,B\n"
REQUEST = task("For tag M-2, " + POWER).replace("inputs.txt", "rig.csv")
WANT = b"4.50 Wh\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [OLD + NEW, NEW + OLD, OLD + DRAFT + NEW, DRAFT + NEW + OLD])
@pytest.mark.parametrize("ext,sep", [("csv", ","), ("tsv", "\t")])
async def test_selected_issue_feeds_every_step(order, ext, sep):
    table = RIG.replace("csv", ext)
    data = (HEADER + DECOY + order).replace(",", sep).encode()
    q, m = await offer(REQUEST.replace("csv", ext), {table: data})
    assert q and q.spec.selector == ("tag", "M-2")
    preview = json.loads(q.preview())
    assert preview["basis"] == [
        dict(name="power", expression="voltage * current", unit="W", exact="3"),
        dict(name="energy", expression="power * duration", unit="Wh", exact="4.5"),
    ]
    assert all(x["match"] == {"tag": "M-2"} for x in preview["sources"].values())
    assert set(q.versions) == {table}
    await accept(q)
    assert q.receipt() and m.files[table] == data and m.promoted == [(1, TARGET, WANT)]
    p = q.project
    for k in p.readings:
        assert p.facts[k].kind == "observed" and len(p.facts[k].lineage) == 1
        assert p.facts[k].alternatives
    assert p.graph.upstream["calc/result"] >= {"step1"}
    assert set(p.derivations) == {"step1", "result"}
    assert not replace(q, spec=replace(q.spec, selector=("tag", "M-02"))).receipt()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "order",
    [
        OLD + NEW.replace("250", ""),
        OLD + NEW + NEW,
        OLD + NEW.replace(",A\n", ",\n"),
        OLD + NEW + "M-2,20,100,30,Z,approved,A\n",
        DRAFT,
        NEW.replace("M-2", "m-2"),
    ],
)
async def test_unresolved_primary_is_not_taken_from_the_similar_record(order):
    data = (HEADER + DECOY + order).encode()
    q, m = await offer(REQUEST, {RIG: data})
    assert not q and not m.promoted and m.files == {RIG: data}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,fmt",
    [
        (POWER + " in Wh", WATT_HOURS.replace(" in Wh", "")),
        (POWER.replace("energy =", "energy [Wh] ="), WATT_HOURS),
        (POWER.replace("power =", "power [kW] =").replace(" in W.", "."), WATT_HOURS),
        (POWER.replace(". Compute", "; compute"), WATT_HOURS),
    ],
)
async def test_each_input_file_is_required_in_the_journal(method, fmt):
    files = {
        "/app/run.txt": ENERGY.replace(b"duration: 90 min\n", b""),
        "/app/time.md": b"duration: 90 min\n",
    }
    q, m = await offer(task(method, fmt).replace("inputs.txt", "run.txt and time.md"), dict(files))
    assert q and q.expected == WANT and set(q.versions) == set(files)
    await accept(q)
    assert all(m.files[k] == v for k, v in files.items())
    (journal,) = [json.loads(data) for key, data in m.files.items() if key.endswith(".journal")]
    assert journal["dependencies"] == q.versions
    assert m.promoted == [(1, TARGET, WANT)]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["x", "v1", "v2", "step1", "datum_X", "other5"])
async def test_a_field_can_look_like_an_internal_name(name):
    raw = f"{name}: 1 m\nobserved: 3 m\npower: 80 mW\n".encode()
    command = task(
        f"Let ratio = observed / {name} in 1. Compute result = power * ratio", output("W", 2)
    )
    q, _ = await offer(command, {SOURCE: raw})
    assert q and q.expected == b"0.24\n"
    assert name in q.fields and q.verify(q.expected).state == State.PASS


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["middle", "final", "constant"])
async def test_same_value_cannot_mask_misbound_input_before_review(monkeypatch, where):
    original = calculation_steps.bind

    def altered(text, aliases):
        if where == "middle" and text == "a / b":
            text = "b / a"
        if where == "final" and text == "ratio * load":
            text = "load / ratio"
        if where == "constant" and text == "a / b":
            text = "1.0 * a / b"
        return original(text, aliases)

    monkeypatch.setattr(calculation_steps, "bind", altered)
    command = task("Calculate ratio = a / b in 1. Calculate force = ratio * load", output("N"))
    q, m = await offer(command, {SOURCE: b"a: 3 mm\nb: 3 mm\nload: 2 N\n"})
    assert not q and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["(", ")", None, "energy +", "1", "a" * 513, "a\n  b\n x", ""])
async def test_malformed_internal_expression_suppresses_a_receipt(raw):
    q, m = await offer(task(), {SOURCE: ENERGY})
    await accept(q)
    q.project.calcs["step1"]["expression"] = raw
    assert not q.receipt() and q.verify(WANT).state != State.PASS
    assert m.promoted == [(1, TARGET, WANT)]


@pytest.mark.asyncio
@pytest.mark.parametrize("precision", [0, 1, 3, 5])
@pytest.mark.parametrize("seed", [271, 389, 487, 613, 839, 947])
async def test_vary_magnitude_precision_and_units_without_intermediate_rounding(seed, precision):
    rng = random.Random(seed)
    distance = rng.randint(1, 10**6)
    period = rng.choice([3, 7, 11, 19, 23, 37])
    travel = rng.randint(1, 97)
    amount = Fraction(distance * travel * 60, period * 1000)
    method = SPEED.replace("m/s", rng.choice(["m/s", "km/h", "mm/s"]))
    rows = [f"distance: {distance} mm", f"elapsed: {period} s", f"duration: {travel} min"]
    rng.shuffle(rows)
    q, m = await offer(
        task(method, output("m", precision)), {SOURCE: ("\n".join(rows) + "\n").encode()}
    )
    assert q and q.project.facts["result"].magnitude == amount
    # Compare with a ratio in metres built without a unit registry.
    assert Fraction(q.expected.decode().strip()) == Fraction(
        round(amount * 10**precision), 10**precision
    )
    await accept(q)
    assert m.files[TARGET] == q.expected and q.receipt()


@pytest.mark.asyncio
@pytest.mark.parametrize("layer", ["proof", "fact", "method", "record"])
@pytest.mark.parametrize("key", ["step1", "result"])
async def test_incomplete_review_state_cannot_issue_a_receipt(layer, key):
    q, m = await offer(task(), {SOURCE: ENERGY})
    assert q
    await accept(q)
    assert q.receipt()
    p = q.project
    if layer == "proof":
        p.derivations[key] = None
    elif layer == "method":
        p.graph.nodes["calc/" + key] = p.graph.nodes[key]
    elif layer == "fact":
        p.facts[key] = p.graph.nodes["calc/" + key]
    else:
        p.readings[next(iter(p.readings))] = [None]
    assert q.verify(WANT).state != State.PASS
    assert not q.receipt() and m.promoted == [(1, TARGET, WANT)]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["4.50 Wh", 4.5, {"line": "4.50 Wh"}])
async def test_reopened_line_must_be_file_bytes(bad):
    q, _ = await offer(task(), {SOURCE: ENERGY})
    assert q and q.verify(bad).state != State.PASS

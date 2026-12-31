"""Independent rate integration must veto only an unambiguous, supported method error."""

from __future__ import annotations

from decimal import Decimal

import pytest

from axiom.checks import State
from axiom.checks.ramps import bind_ramps
from axiom.forms import prepare
from tests.memory import project

SPRING = "Determine the strain energy in an initially unloaded linear spring."
ENERGY = "Power ramps linearly from zero. Find the supplied energy."
MOTION = "The vehicle moves from rest with uniform acceleration on a straight line. Determine distance."
VOLUME = "The volume flow rate varies linearly from zero. Find the volume moved."
MASS = "The mass flow decreases linearly from zero. Compute signed mass."

MODELS = [
    (SPRING, ("compression", 12, "cm"), ("stiffness", "0.50", "kN/m"), "energy", "J", "3.6", True),
    (ENERGY, ("duration", 10, "min"), ("end_power", 36, "kW"), "work", "kWh", "3", False),
    (MOTION, ("time", 3, "s"), ("accel", 8, "m/s2"), "distance", "m", "36", True),
    (VOLUME, ("elapsed", 6, "min"), ("final_flow", 125, "L/s"), "net_volume", "m3", "22.5", False),
    (MASS, ("time", 5, "s"), ("final_mass_flow", -550, "g/s"), "mass", "kg", "-1.375", False),
]


def sample(row, *, fault="", policy="E", duplicate=False, old=False, qualifier=""):
    words, x, y, q, result, _, slope = row
    data, inputs = {}, []
    more = [("parallel", x[1], x[2])]
    if duplicate:
        more.append(("interval", x[1], x[2]))
    if qualifier:
        words += " " + qualifier
    string = words + "\nRead params.txt. Save note.txt in the task folder."
    body = "status: approved\nrevision: P4\n"
    for name, v, label in (x, y, *more):
        body += f"{name}: {v} {label}\n"
        inputs.append(
            dict(
                key=name,
                value=Decimal(str(v)) if name != x[0] or not old else 1,
                unit=label,
                sources=[dict(path="params.txt", field=name)],
            )
        )
    data["/app/params.txt"] = body.encode()
    expr = "*".join([x[0], y[0], *([x[0]] if slope else [])])
    if fault != "rectangle":
        expr = "(" + expr + ")/2"
    if fault == "scale":
        expr = "0.95*" + expr
    if fault == "alias":
        expr = expr.replace(x[0], "parallel", 1)
    if fault == "reverse":
        expr = "-(" + expr + ")"
    obj, mem = project(data, string, policy)
    plan = dict(
        inputs=inputs,
        calculations=[dict(key=q, expression=expr, unit=result)],
        outputs=[dict(path="note.txt", text="{{" + q + "}} " + result)],
    )
    return obj, mem, plan


@pytest.mark.asyncio
@pytest.mark.parametrize("row", MODELS)
@pytest.mark.parametrize("policy", list("CDE"))
@pytest.mark.parametrize("stale", [False, True])
async def test_physics_and_source_version_control(row, policy, stale):
    obj, mem, plan = sample(row, policy=policy, old=stale)
    result = await obj.run(**plan)
    assert not result["unresolved"]
    assert obj.repairs == int(stale)
    assert len(obj.relations) == 1
    assert obj.facts[row[3]].value == Decimal(row[5])
    output = mem.files["/app/note.txt"].decode().strip().split()
    assert Decimal(output[0]) == Decimal(row[5]) and output[1] == row[4]
    (check,) = obj.physical(probe=True)
    assert check.state == State.PASS and check.outputs == ("/app/note.txt",)
    assert set(check.evidence) == {row[1][0], row[2][0]}
    assert len(mem.promoted) == 1 + int(stale)


@pytest.mark.parametrize("row", MODELS)
@pytest.mark.parametrize("fault", ["rectangle", "reverse", "alias", "scale"])
def test_reject_bad_method_before_delivery(row, fault):
    obj, mem, plan = sample(row, fault=fault)
    with pytest.raises(ValueError, match="physical relation"):
        obj.plan(**plan)
    assert not mem.promoted and "/app/note.txt" not in mem.files
    if fault == "alias":
        assert obj.physical()[0].state == State.PASS
        assert obj.physical(probe=True)[0].state == State.FAIL


@pytest.mark.parametrize("row", MODELS)
def test_no_unrequested_method_correction_on_control(row):
    obj, mem, plan = sample(row, policy="B", fault="rectangle")
    obj.plan(**plan)
    assert not obj.relations and not mem.promoted


@pytest.mark.parametrize("row", MODELS)
@pytest.mark.parametrize(
    "qualification",
    [
        "There is a delay.",
        "Account for losses.",
        "Use a piecewise description.",
        "The initial state has a nonzero initial offset.",
        "Consider two stages of operation.",
    ],
)
def test_irrelevant_or_qualified_law_cannot_veto(row, qualification):
    obj, mem, plan = sample(row, fault="rectangle", qualifier=qualification)
    obj.plan(**plan)
    assert not obj.relations


@pytest.mark.parametrize(
    "words",
    [
        "Compute elastic energy for a spring with zero initial force.",
        "Estimate the elastic energy of a pre-loaded linear spring.",
        "Find the potential energy for a linear spring with no specified preload.",
        "Calculate strain energy in a non-linear spring with zero initial force.",
        "The spring data are incomplete. Compute an area.",
        "Do not assume a linear spring with zero initial force. Find its strain energy.",
        "A linear spring has zero initial force. Find constant force instead of strain energy.",
    ],
)
def test_ambiguous_premises(words):
    obj, mem, plan = sample((words, *MODELS[0][1:]), fault="rectangle")
    obj.plan(**plan)
    assert not obj.relations


def test_duplicate_coordinate_and_mismatched_frame():
    obj, _, plan = sample(MODELS[1], duplicate=True, fault="rectangle")
    obj.plan(**plan)
    assert not obj.relations
    obj, _, plan = sample(MODELS[3])
    plan["inputs"][0]["frame"] = "A"
    plan["inputs"][1]["frame"] = "B"
    with pytest.raises(ValueError, match="different coordinate"):
        obj.plan(**plan)


@pytest.mark.asyncio
async def test_signed_area_direction_is_required():
    obj, _, plan = sample((MASS.replace("signed", ""), *MODELS[4][1:]))
    obj.plan(**plan)
    assert not obj.relations


def test_do_not_infer_from_units_ordinary_steady_power():
    assert not bind_ramps(
        "Compute the energy used from a steady load.",
        {"x": {"unit": "s", "value": "1"}, "v": {"unit": "W", "value": "4"}},
        {"time": "x", "end_power": "v"},
        {"total": ("energy", "J")},
    )


@pytest.mark.asyncio
async def test_form_links_readings_and_protects_physics():
    prompt = (
        ENERGY
        + "\nRead log.csv. Write calc.csv with this header and one data row for Y6:\nID,Energy (kWh)"
    )
    data = {
        "/app/log.csv": b"id,duration [s],final_power [kW],revision,status\nY6,900,80,U2,approved\n"
    }
    obj, mem = project(data, prompt)
    form = await prepare(obj.io, obj.budget)
    assert form and len(form.relations) == 1
    args = form.compile({"energy": "duration*final_power"})
    with pytest.raises(ValueError, match="physical relation"):
        obj.plan(**args)
    assert not mem.promoted

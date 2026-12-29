"""Known-wrong dimensions can match in value on the drawing used for a draft."""

from dataclasses import replace
from decimal import Decimal as D

import pytest

from axiom.checks import State
from axiom.forms import prepare
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

SOURCE = b"""tag,dimension,value,unit,revision,status
F9,Length,4000,mm,Q4,approved
F9,Width,2,m,Q4,approved
F9,Thickness,2000,mm,Q4,approved
F12,Thickness,185,mm,P2,approved
"""
TASK = """Read dimensions.csv.
Find the rectangular footprint area and volume of a uniform solid with constant thickness.
Write measurements.csv as one data row for F9:
Tag,Area (m2),Volume (m3)
"""
PATH = "/app/measurements.csv"
INPUT = "/app/dimensions.csv"


async def task(text=TASK, source=SOURCE, policy="E"):
    p, m = project({INPUT: source}, text, policy)
    f = await prepare(p.io, p.budget)
    assert f
    return f, p, m


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["C", "D", "E"])
@pytest.mark.parametrize(
    "bad",
    [
        {"area": "length*thickness", "volume": "area*width"},
        {"area": "length*width", "volume": "area*width"},
        {"area": "width*width*2", "volume": "area*thickness"},
        {"area": "length*thickness", "volume": "length*width*thickness"},
        {"area": "length*width", "volume": "2*area*thickness"},
    ],
)
async def test_different_basis_rejected_at_coincidence_and_wrong_scale(arm, bad):
    form, p, m = await task(policy=arm)
    with pytest.raises(ValueError, match="physical relation"):
        p.plan(**form.compile(bad))
    assert not m.promoted and m.files == {INPUT: SOURCE}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "area,volume",
    [
        ("length*width", "area*thickness"),
        ("width/(1/length)", "width*length*thickness"),
        ("width*(length/2)*2", "area*(thickness+thickness)/2"),
    ],
)
async def test_exact_alternative_methods_are_accepted_and_reopened(area, volume):
    form, p, m = await task()
    p.plan(**form.compile(dict(area=area, volume=volume)))
    before = {k: v.value for k, v in p.facts.items()}
    await p.first_save(dependencies=form.versions)
    await p.audit()
    assert before == {k: v.value for k, v in p.facts.items()}
    assert m.files[PATH].decode().splitlines()[-1] == "F9,8,16"
    substantive = [c for c in p.checks if c.key.startswith("physical/")]
    assert len(substantive) == 2
    for c in substantive:
        assert c.state == State.PASS and c.evidence and c.outputs == (PATH,)
        assert all(e in p.graph.nodes for e in c.evidence)
    assert not p.report()["unresolved"]
    assert not p.graph.stale and not p.repairs and len(m.promoted) == 1
    assert any(c.state == State.FAIL for c in p.validate({PATH: m.files[PATH].replace(b"16", b"8")}))
    p.facts["area"] = replace(p.facts["area"], value=D("8.1"))
    checks = p.validate(m.files)
    assert any(c.key == "physical/area" and c.state == State.FAIL for c in checks)
    assert m.files[INPUT] == SOURCE


@pytest.mark.asyncio
async def test_recovery_after_bad_method_keeps_evidence_and_uses_another_formula():
    wrong = {"area": "length*thickness", "volume": "area*width"}
    right = {"area": "length*width", "volume": "area*thickness"}
    script = [
        [call("fill_table", wrong, "mistake")],
        [call("fill_table", right, "correct")],
        "Reviewed.",
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator({INPUT: SOURCE}, TASK, model, real_storage=True)
        await ev.run(url)
    assert "physical relation" in str(model.seen[1]["messages"])
    assert len(ev.memory.promoted) == 1
    assert ev.memory.files[PATH].endswith(b"F9,8,16\n")
    assert ev.logs[-1]["form_errors"] == 1 and ev.logs[-1]["form_saved"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "condition",
    [
        "Calculate a rectangular section and the volume.",
        "Use the rectangular footprint with a service opening and a uniform thickness.",
        "Use the outer rectangular footprint minus a tapered recess.",
        "For three objects find total rectangular footprint area and volume.",
        "Find the rectangular footprint and calculate the exterior surface area.",
        "Calculate the total exposed area of a block with a rectangular footprint.",
        "With a rectangular footprint in plan find the area of the north wall.",
        "Use the rectangular footprint as the base but use the diagonal for the length.",
        "The footprint is not rectangular. Find area and volume.",
        "Calculate the rectangular footprint after applying a waste factor.",
        "If the plan is a rectangular footprint use it. Otherwise use the survey.",
        "For the sloping site calculate the rectangular footprint and volume.",
        "The rectangular footprint has a thickness varying in two directions.",
        "Use half the rectangular footprint area, plus the volume allowance.",
        "Use the rectangular footprint but ignore the width. Length means the perimeter.",
    ],
)
async def test_unsubstantiated_premises_do_not_create_hard_constraints(condition):
    form, _, _ = await task(TASK.replace(TASK.splitlines()[1], condition))
    assert not form.relations


@pytest.mark.asyncio
async def test_requested_area_alone_needs_no_guess_about_thickness():
    text = TASK.replace(TASK.splitlines()[1], "Find the rectangular footprint area.").replace(
        ",Volume (m3)", ""
    )
    form, p, m = await task(text)
    assert [r.target for r in form.relations] == ["area"]
    p.plan(**form.compile({"area": "width*length"}))
    await p.first_save(dependencies=form.versions)
    await p.audit()
    assert m.files[PATH].endswith(b"F9,8\n") and not p.report()["unresolved"]


@pytest.mark.asyncio
async def test_no_assumptions_from_the_filename_or_ambiguous_geometry():
    f, _, _ = await task(source=SOURCE.replace(b"Length", b"Perimeter"))
    assert not f.relations
    f, _, _ = await task(source=SOURCE.replace(b"4000", b"-14"))
    assert not f.relations
    f, _, _ = await task(source=SOURCE.replace(b"F12", b"F9").replace(b"Thickness,185", b"Height,185"))
    assert not f.relations


@pytest.mark.asyncio
async def test_generic_reviewer_has_the_same_input_view_but_no_automatic_detection():
    f, p, m = await task(policy="B")
    p.plan(**f.compile({"area": "length*thickness", "volume": "area*width"}))
    await p.first_save(dependencies=f.versions)
    await p.audit()
    assert not any(c.key.startswith("physical/") for c in p.checks)
    assert m.files[PATH].endswith(b"F9,8,16\n")

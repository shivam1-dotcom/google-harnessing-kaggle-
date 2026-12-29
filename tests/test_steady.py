"""Sourced steady calculations, negative controls and evidence changes."""

from __future__ import annotations

from decimal import Decimal

import pytest

from axiom.checks import State
from axiom.checks.steady import bind_steady
from axiom.forms import prepare
from tests.memory import project

LOAD = "At ideal DC load R7, compute constant input power and energy consumed over the duration."
DUCT = (
    "For a rectangular duct at steady state with fully open section, use the clear dimensions, "
    "uniform axial velocity and constant fluid density. Compute the volumetric flow and mass flow rate."
)
ELECTRIC = [
    ("voltage", 18, "V"),
    ("current", 250, "mA"),
    ("duration", 40, "min"),
]
LIQUID = [
    ("width", 50, "mm"),
    ("height", 5, "cm"),
    ("velocity", 2, "m/s"),
    ("density", 980, "kg/m3"),
]
OUTPUTS = {
    LOAD: (("power", "W", "voltage*current", "4.5"), ("energy", "Wh", "power*duration", "3")),
    DUCT: (("flow", "L/s", "width*height*velocity", "5"), ("mass_flow", "kg/s", "density*flow", "4.9")),
}


def setup(prompt, policy="E", stale=False, mutation=None):
    observations = LIQUID if prompt == DUCT else ELECTRIC
    outputs = OUTPUTS[prompt]
    text = prompt + "\nUse primary.txt. Write balance.txt and quantities.csv."
    expressions = [dict(key=k, unit=u, expression=expr) for k, u, expr, _ in outputs]
    if mutation:
        i, expr = mutation
        expressions[i]["expression"] = expr
    fields = []
    body = "revision: T3\nstatus: approved\n"
    for i, (name, x, label) in enumerate(
        [*observations, ("spare", observations[0][1], observations[0][2])]
    ):
        body += f"{name}: {x} {label}\n"
        fields.append(
            dict(
                key=name,
                unit=label,
                value=x * 2 if stale and i == 0 else x,
                sources=[dict(path="primary.txt", field=name)],
            )
        )
    obj, mem = project({"/app/primary.txt": body.encode()}, text, policy)
    plan = dict(
        inputs=fields,
        calculations=expressions[::-1],
        outputs=[
            dict(path="balance.txt", text=" ".join("{{" + k + "}} " + u for k, u, _, _ in outputs)),
            dict(
                path="quantities.csv",
                rows=[
                    ["Measure", "Result", "Unit"],
                    *[[k, "{{" + k + "}}", u] for k, u, _, _ in outputs],
                ],
            ),
        ],
    )
    return obj, mem, plan


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", [LOAD, DUCT])
@pytest.mark.parametrize("stale", [True, False])
@pytest.mark.parametrize("policy", list("CDE"))
async def test_two_checks_revalidated_after_changes(prompt, stale, policy):
    p, mem, plan = setup(prompt, policy, stale)
    original = mem.files["/app/primary.txt"]
    summary = await p.run(**plan)
    assert not summary["unresolved"] and p.repairs == int(stale)
    assert len(p.relations) == 2 and p.audit_complete
    checks = p.physical(probe=True)
    assert len(checks) == 2 and all(c.state == State.PASS for c in checks)
    for (k, u, _, expected), c in zip(OUTPUTS[prompt], checks, strict=True):
        assert p.facts[k].value == Decimal(expected)
        assert c.key == "physical/" + k
        assert set(c.outputs) == {"/app/balance.txt", "/app/quantities.csv"}
        assert "spare" not in c.evidence
        assert f"{expected} {u}" in mem.files["/app/balance.txt"].decode()
        assert f"{k},{expected},{u}" in mem.files["/app/quantities.csv"].decode()
    assert mem.files["/app/primary.txt"] == original


@pytest.mark.parametrize(
    ("prompt", "index", "bad"),
    [
        (LOAD, 0, "voltage*current/2"),
        (LOAD, 1, "-power*duration"),
        (LOAD, 0, "current*spare"),
        (LOAD, 1, "duration*power*0.9"),
        (DUCT, 0, "width*width*velocity"),
        (DUCT, 0, "height*spare*velocity"),
        (DUCT, 1, "flow*density*0.98"),
        (DUCT, 1, "flow*density*height/width"),
    ],
)
def test_check_dependency_not_only_arithmetic(prompt, index, bad):
    p, mem, plan = setup(prompt, mutation=(index, bad))
    with pytest.raises(ValueError, match="physical relation"):
        p.plan(**plan)
    assert not mem.promoted
    ordinary, _, plan = setup(prompt, "B", mutation=(index, bad))
    ordinary.plan(**plan)
    assert not ordinary.relations


@pytest.mark.parametrize(
    ("original", "edit", "replacement"),
    [
        (LOAD, "ideal DC", "non-ideal DC"),
        (LOAD, "ideal DC", "AC"),
        (LOAD, "ideal DC", "DC"),
        (LOAD, "constant", "variable"),
        (LOAD, "constant", "rippled"),
        (LOAD, "energy", "energy after a 5% loss"),
        (LOAD, "compute", "do not assume"),
        (LOAD, "load", "load with series resistance"),
        (LOAD, "input", "pulsed input"),
        (LOAD, "constant", "steady but intermittent"),
        (LOAD, "ideal DC", "ideal DC motor"),
        (DUCT, "steady state", "an unknown state"),
        (DUCT, "duct", "duct with a baffle"),
        (DUCT, "uniform axial", "nonuniform axial"),
        (DUCT, "uniform axial", "uniform"),
        (DUCT, "fully open", "open"),
        (DUCT, "clear", "external"),
        (DUCT, "uniform axial velocity", "peak axial velocity"),
        (DUCT, "duct", "duct at an angle"),
        (DUCT, "constant", "varying"),
        (DUCT, "fully open", "partially blocked"),
        (DUCT, "uniform axial", "axial"),
        (DUCT, "constant fluid", "variable fluid"),
        (DUCT, "uniform axial", "no uniform axial"),
        (DUCT, "section", "section with leakage"),
        (DUCT, "section", "section with swirl"),
    ],
)
def test_no_borrowed_assumptions(original, edit, replacement):
    p, _, plan = setup(original)
    catalog = {item["key"]: item for item in plan["inputs"]}
    fields = {i["key"]: (i["key"], i["unit"]) for i in plan["calculations"]}
    assert edit in original
    assert not bind_steady(
        original.replace(edit, replacement), catalog, {k: k for k in catalog}, fields
    )


def test_mixed_or_repeated_sources():
    p, _, plan = setup(LOAD)
    plan["inputs"][0]["sources"][0]["field"] = "nominal"
    p.plan(**plan)
    assert not p.relations
    p, _, plan = setup(DUCT)
    plan["inputs"].append(
        dict(key="width_2", unit="m", value=2, sources=[dict(path="primary.txt", field="width")])
    )
    p.plan(**plan)
    assert not p.relations
    p, _, plan = setup(LOAD)
    plan["inputs"][0]["value"] = -9
    p.plan(**plan)
    assert not p.relations


def test_partial_knowledge_allows_only_volume_flow():
    obj, _, plan = setup(DUCT)
    data = {v["key"]: v for v in plan["inputs"]}
    fields = {i["key"]: (i["key"], i["unit"]) for i in plan["calculations"]}
    rules = bind_steady(
        DUCT.replace("constant fluid density", "a stated density"), data, {k: k for k in data}, fields
    )
    assert [rule.unit for rule in rules] == ["m3/s"]


def test_renamed_field_is_not_an_independent_printed_role():
    p, _, plan = setup(DUCT)
    plan["inputs"][-1]["sources"] = [dict(path="second.txt", field="clear_width")]
    p.plan(**plan)
    assert not p.relations


@pytest.mark.parametrize(
    "malformed", [4, None, "not a source", {}, [{"field": "value", "match": "id"}]]
)
def test_invalid_source_cannot_bind_a_physical_check(malformed):
    _, _, plan = setup(LOAD)
    plan["inputs"][0]["sources"] = malformed
    catalog = {item["key"]: item for item in plan["inputs"]}
    assert not bind_steady(LOAD, catalog, {k: k for k in catalog}, {"power": ("power", "W")})


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", [LOAD, DUCT])
async def test_bound_table_with_unambiguous_primary_roles(prompt):
    obs = LIQUID if prompt == DUCT else ELECTRIC
    columns = OUTPUTS[prompt]
    header = "ID," + ",".join(f"{name.title()} ({u})" for name, u, _, _ in columns)
    ask = (
        prompt
        + "\nRead schedule.csv. Write amounts.csv with this header and one data row for R7:\n"
        + header
    )
    content = "id," + ",".join(f"{name} [{u}]" for name, _, u in obs) + ",revision,status\n"
    content += "R7," + ",".join(str(v) for _, v, _ in obs) + ",Q5,approved\n"
    p, mem = project({"/app/schedule.csv": content.encode()}, ask)
    form = await prepare(p.io, p.budget)
    assert form and len(form.relations) == 2
    bad = {name: expr for name, _, expr, _ in columns}
    bad[columns[1][0]] += "/2"
    with pytest.raises(ValueError, match="physical relation"):
        p.plan(**form.compile(bad))
    assert not mem.promoted

"""Review the object's dimensions both before saving and when evidence changes."""

from copy import deepcopy

import pytest

from axiom.checks import State
from axiom.checks.relations import linked_rectangle
from axiom.repair import Regression, RejectedMethod
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_physical_links import INPUT, PATH, SOURCE, TASK, task


def general(width=2):
    fields = []
    for name, label, x, unit in (
        ("a", "Length", 4000, "mm"),
        ("b", "Width", width, "m"),
        ("c", "Thickness", 2, "m"),
    ):
        fields.append(
            dict(
                key=name,
                unit=unit,
                value=x,
                sources=[
                    dict(
                        path=INPUT,
                        field="value",
                        match={"dimension": label, "tag": "F9"},
                        unit_field="unit",
                    )
                ],
            )
        )
    return dict(
        inputs=fields,
        calculations=[
            dict(key="area", unit="m2", expression="b*a"),
            dict(key="volume", unit="m3", expression="c*area"),
        ],
        outputs=[
            dict(
                path=PATH, rows=[["Tag", "Area (m2)", "Volume (m3)"], ["F9", "{{area}}", "{{volume}}"]]
            )
        ],
    )


@pytest.mark.parametrize("value", [-2, 0])
@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.asyncio
async def test_no_initial_or_later_sign_substitution(value, policy):
    invalid = SOURCE.replace(b"Width,2,m", f"Width,{value},m".encode())
    p, m = project({INPUT: invalid}, TASK, policy)
    with pytest.raises(RejectedMethod, match="width dimension must be positive"):
        p.plan(**general(value))
    assert not m.promoted
    # A draft using the previous, positive issue cannot acquire a sign
    # correction from a later nonpositive observation.
    p, m = project({INPUT: SOURCE}, TASK, policy)
    p.plan(**general())
    await p.first_save()
    first = m.files[PATH]
    m.files[INPUT] = invalid
    with pytest.raises(Regression, match="width dimension"):
        await p.audit()
    assert p.facts["b"].magnitude == 2 and p.facts["area"].magnitude == 8
    assert len(m.promoted) == 1 and m.files[PATH] == first and m.files[INPUT] == invalid
    assert not p.audit_complete and not p.repairs
    assert any(c.key == "source/b" and c.state == State.FAIL for c in p.checks)
    # Recover from the same project after a genuinely valid observation.
    m.files[INPUT] = SOURCE.replace(b"Width,2,m,Q4", b"Width,3000,mm,Q5")
    await p.audit()
    assert p.repairs == 1 and m.files[PATH].endswith(b"F9,12,24\n")
    assert p.audit_complete and not p.report()["unresolved"]


@pytest.mark.asyncio
@pytest.mark.parametrize("width", ["-5", "0", "6"])
async def test_issue_required_before_first_release(width):
    raw = SOURCE.replace(b"Width,2,m,Q4", f"Width,{width},m,R3".encode())
    p, m = project(
        {INPUT: raw}, TASK + "\nDo not produce outputs until the authoritative issue is confirmed.", "E"
    )
    assert p.io.contracts.require_issue
    p.plan(**general())
    assert len(p.relations) == 2
    if width == "6":
        await p.first_save()
        assert len(m.promoted) == 1
        assert m.files[PATH].endswith(b"F9,24,48\n")
    else:
        with pytest.raises(Regression, match="width dimension"):
            await p.first_save()
        assert not m.promoted and PATH not in m.files


def test_roles_must_be_independent_of_estimates_and_keys():
    fields = {s["key"]: s for s in general()["inputs"]}
    columns = {"area": ("footprint area", "ft2"), "volume": ("gross volume", "m3")}
    for phrase in (
        "signed coordinates",
        "offsets",
        "datum",
        "service opening",
        "tapered recess",
        "non-uniform slab",
    ):
        assert not linked_rectangle(TASK + " Use " + phrase + ".", fields, columns)
    assert len(linked_rectangle(TASK, fields, columns)) == 2
    for mutation in ({"tag": "F12"}, {"tag": "F9", "ID": "F9"}, {"dimension": "Length"}, {"tag": None}):
        alternate = deepcopy(fields)
        alternate["b"]["sources"][0]["match"].update(mutation)
        assert not linked_rectangle(TASK, alternate, columns)
    assert not linked_rectangle(TASK, dict(fields, second=fields["a"]), columns)
    fields["b"]["sources"].append(fields["a"]["sources"][0])
    assert not linked_rectangle(TASK, fields, columns)


@pytest.mark.asyncio
async def test_restrict_guard_to_required_axes():
    text = TASK.replace("area and volume", "area").replace(",Volume (m3)", "")
    form, p, m = await task(text, SOURCE.replace(b"Thickness,2000", b"Thickness,0"))
    p.plan(**form.compile({"area": "length*width"}))
    await p.first_save(dependencies=form.versions)
    await p.audit()
    assert m.files[PATH].endswith(b"F9,8\n") and not p.report()["unresolved"]


@pytest.mark.asyncio
async def test_cannot_reissue_a_rejected_solid_by_switching_menus():
    raw = SOURCE.replace(b"Width,2,m", b"Width,-2,m")
    plan = {"area": "length*width", "volume": "area*thickness"}
    positive = "Everything passed inspection."
    script = [
        [call("fill_table", plan, "p")],
        [call("show_tools", {}, "s")],
        [call("write_file", dict(path=PATH, content="Tag,Area (m2),Volume (m3)\nF9,8,16\n"), "w")],
        positive,
        positive,
        positive,
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator({INPUT: raw}, TASK, model, real_storage=True)
        reply = await ev.run(url)
    assert positive not in reply and PATH in reply and "physical check" in reply
    assert PATH not in ev.memory.files and not ev.memory.promoted
    assert ev.logs[-1]["held_methods"] == 1 and len(ev.completed) == 1

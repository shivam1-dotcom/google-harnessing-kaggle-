"""Match physical instructions consistently when file names contain engineering terms."""

import json

import pytest

from axiom.checks.relations import rectangle
from axiom.checks.steady import bind_steady
from axiom.forms import Layout
from axiom.repair import RejectedMethod
from tests.memory import project
from tests.test_live_schedules import PROMPT
from tests.test_schedules import BASE, CORRECT, EXPECTED, SOURCE, TEXT, UPDATES, amended, build
from tests.test_steady import DUCT, LOAD, setup


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", ["source", "update", "destination"])
@pytest.mark.parametrize(
    "stem", ["loads", "changes", "current", "peak", "grid/series", "profile", "standby"]
)
async def test_declared_file_names_cannot_cancel_the_engineering_check(slot, stem):
    template = TEXT
    first, second = SOURCE, UPDATES
    if slot == "source":
        first = "/app/" + stem + ".csv"
        template = template.replace("readings.csv", first[5:])
    elif slot == "update":
        second = "/app/" + stem + ".json"
        template = template.replace("amend.json", second[5:])
    else:
        template = template.replace("report.md", stem + ".md")
    files = {first: BASE, second: amended()}
    p, m, f = await build(template, files)
    assert f is not None
    offer = f.proposal(p.io, p.budget, "E")
    assert offer is not None and offer.restore(f) == CORRECT
    assert set(json.loads(offer.preview)["sources"]) == set(files)
    p.plan(**f.compile(CORRECT))
    await p.first_save(dependencies=f.versions)
    await p.audit()
    assert m.files["/app/values.csv"] == EXPECTED
    assert all(m.files[k] == v for k, v in files.items())
    assert not p.report()["unresolved"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "word",
    [
        "losses",
        "standby loads",
        "an unknown voltage",
        "peak current",
        "series resistance",
        "a variable load",
        "duty cycle",
        "changes to current",
    ],
)
async def test_qualifications_outside_a_path_remain_in_force(word):
    text = TEXT.replace("current.", f"current with {word}.").replace("report.md", "loads.md")
    _, m, f = await build(text)
    assert f is None and not m.promoted


@pytest.mark.parametrize("file", ["changes.txt", "standby.txt", "average.txt", "loads.txt"])
def test_linked_plan_still_checks_a_wrong_equation_when_names_change(file):
    p, m, plan = setup(LOAD, mutation=(0, "voltage*current/2"))
    p, m = project(m.files, p.io.contracts.instruction.replace("balance.txt", file), "E")
    plan["outputs"][0]["path"] = file
    with pytest.raises(RejectedMethod):
        p.plan(**plan)
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "term",
    [
        "every result",
        "each result",
        "each computed column",
        "every calculated output",
        "the results",
        "all result cells",
    ],
)
async def test_each_requested_result_has_an_explicit_layout(term):
    body = (
        PROMPT.rsplit("Please calculate", 1)[0]
        + "Please use live formulas for "
        + term
        + " in the workbook.\nList the results and governing revision in the note."
    )
    p, m, f = await build(body)
    assert f and f.columns and f.proposal(p.io, p.budget, "E")
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "term",
    [
        "some results",
        "each input",
        "every column except power",
        "the second result",
        "all results with a chart",
        "an estimate",
        "the first result",
        "every result when approved",
    ],
)
async def test_partial_scope_cannot_authorize_the_whole_file(term):
    body = PROMPT.rsplit("Please calculate", 1)[0] + "Please use live formulas for " + term + "."
    _, m, f = await build(body)
    assert f is None and not m.promoted


def geometry(words):
    aliases = {"length": "a", "width": "b", "thickness": "c"}
    catalog = {key: dict(field=field, value="2", unit="m") for field, key in aliases.items()}
    layout = Layout(
        ["Tag", "Area (m2)", "Volume (m3)"],
        {"area": ("Area", "m2"), "volume": ("Volume", "m3")},
        "P-4",
        "Sheet1",
    )
    return rectangle(words, layout, catalog, aliases)


@pytest.mark.parametrize(
    "object_name", ["foundation pad", "concrete slab", "base plate", "pad", "slab", "block"]
)
@pytest.mark.parametrize(
    "desc", ["Find the plan area and volume.", "Report footprint area and volume."]
)
def test_named_rectangular_solid_and_explicit_plan_request(object_name, desc):
    laws = geometry(f"A rectangular {object_name} has constant thickness. {desc}")
    assert [v.target for v in laws] == ["area", "volume"]
    assert [len(v.factors) for v in laws] == [2, 3]


@pytest.mark.parametrize(
    "extra",
    [
        "2 openings",
        "chamfered corners",
        "rounded corners",
        "an inclined top",
        "half the footprint",
        "a tapered face",
        "a 5% allowance",
        "a recess",
        "nonuniform depth",
        "another block",
        "a notch",
        "a rebate",
        "a void",
        "an opening",
        "offset edges",
    ],
)
def test_no_qualified_solid_is_granted_a_simplified_result(extra):
    assert not geometry(
        "A rectangular base plate has constant thickness and "
        + extra
        + ". Compute its plan area and volume."
    )


@pytest.mark.parametrize(
    "desc",
    [
        "A rectangular trench has uniform thickness.",
        "A circular pad has uniform thickness.",
        "A rectangular opening in a slab has constant depth.",
        "A pad beside a rectangular field has uniform thickness.",
    ],
)
def test_the_adjective_must_apply_to_the_right_object(desc):
    assert not geometry(desc + " Compute plan area and volume.")


def flow(scope):
    p, _, plan = setup(DUCT)
    inputs = {r["key"]: r for r in plan["inputs"] if r["key"] != "spare"}
    outputs = {item["key"]: (item["key"], item["unit"]) for item in plan["calculations"]}
    return bind_steady(scope, inputs, {k: k for k in inputs}, outputs)


LOCAL = DUCT.replace(" at steady state", "")


@pytest.mark.parametrize(
    "description",
    [
        LOCAL,
        LOCAL.replace("fluid", "air"),
        LOCAL.replace("fluid", "water"),
        LOCAL.replace("volumetric flow", "volume flow"),
    ],
)
def test_one_section_instantaneous_rates_use_the_given_normal_speed(description):
    assert {r.unit for r in flow(description)} == {"m3/s", "kg/s"}


@pytest.mark.parametrize(
    "extra",
    [
        "pulsating",
        "unsteady",
        "compressible",
        "under unknown conditions",
        "variable",
        "reversing",
        "with leakage",
        "with a blockage",
        "with a time average",
        "transient",
        "at peak velocity",
        "nonuniform",
        "with two outlets",
        "during startup",
        "averaged over a cycle",
        "including bypass flow",
    ],
)
def test_no_averaging_or_unstated_time_extrapolation(extra):
    assert not flow(LOCAL + " The flow is " + extra + ".")


@pytest.mark.asyncio
@pytest.mark.parametrize("tag", ["ideal DC", "steady", "constant voltage and current"])
async def test_a_file_name_is_not_a_physical_boundary_condition(tag):
    text = TEXT.replace(
        "steady ideal DC load at constant voltage and current",
        "ideal DC load" if tag != "ideal DC" else "steady load",
    )
    text = text.replace("report.md", f'"{tag}.md"')
    _, m, f = await build(text)
    assert f is None and not m.promoted

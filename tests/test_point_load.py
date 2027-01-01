"""An equal split is insufficient evidence even where the stated load is central."""

from copy import deepcopy
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.point_load import PointReaction, bind_point, stated
from axiom.forms import prepare
from axiom.project import complete
from axiom.repair import Regression, RejectedMethod
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

TEXT = """Read loads.txt.
For simply supported beam R9 use a single downward point load. Neglect beam weight.
Give the upward reactions as positive magnitudes.
Write report.csv as one row for R9:
ID,Left reaction (N),Right reaction (kN)
"""
RAW = b"point load: 8 kN\nspan: 5600 mm\noffset from left support: 1.4 m\nrevision: L2\nstatus: approved\n"
SRC = "/app/loads.txt"
CSV = "/app/report.csv"
DATA = {SRC: RAW}
LEFT = "point_load*(span-offset_from_left_support)/span"
RIGHT = "point_load*offset_from_left_support/span"
GOOD = {"left_reaction": LEFT, "right_reaction": "point_load-left_reaction"}


async def setup(raw=RAW, text=TEXT, policy="E"):
    p, mem = project({SRC: raw}, text, policy)
    form = await prepare(p.io, p.budget)
    assert form
    return p, mem, form


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["left", "right"])
@pytest.mark.parametrize(
    "distance,left,right",
    [
        ("1.4", 6000, 2),
        ("0", 8000, 0),
        ("5.6", 0, 8),
        ("2.8", 4000, 4),
        ("0.7", 7000, 1),
    ],
)
async def test_signed_balance_and_role_direction(origin, distance, left, right):
    raw = RAW.replace(b"1.4", distance.encode()).replace(b"left", origin.encode())
    p, mem, form = await setup(raw)
    assert len(form.relations) == 2 and all(isinstance(r, PointReaction) for r in form.relations)
    assert not form.assumptions
    program = GOOD.copy()
    if origin == "right":
        program["left_reaction"] = RIGHT.replace("left", "right")
        left, right = right * 1000, left // 1000
    p.plan(**form.compile(program))
    before = deepcopy(p.facts)
    assert complete(p.physical(probe=True)) and p.facts == before
    await p.first_save(dependencies=form.versions)
    await p.audit()
    assert tuple(c.state for c in p.checks if c.key.startswith("physical/")) == (State.PASS, State.PASS)
    assert complete(p.checks)
    assert mem.files[CSV].endswith(f"R9,{left},{right}\n".encode())
    assert mem.files[SRC] == raw and len(mem.promoted) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "offset,method",
    [
        ("2.8", "point_load/2"),
        ("2.8", RIGHT),
        ("2.8", "point_load*span/(4*offset_from_left_support)"),
        ("0", "point_load"),
        ("5.6", "point_load - point_load"),
        ("1.4", "point_load*3/4"),
    ],
)
async def test_wrong_at_other_positions_is_a_failure_before_first_save(offset, method):
    p, m, f = await setup(RAW.replace(b"1.4", offset.encode()))
    args = GOOD | {"left_reaction": method}
    with pytest.raises(RejectedMethod) as error:
        p.plan(**f.compile(args))
    check = error.value.check
    assert check.state is State.FAIL and "Fails" in check.reason
    assert CSV in check.outputs and not m.promoted
    target, candidate, condition = f.replacement(args, check)
    assert (target, candidate, condition) == ("left_reaction", LEFT, "")
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "edit",
    [
        (b"1.4", b"-1.4"),
        (b"1.4", b"5.60001"),
        (b"5600", b"-5600"),
        (b"5600", b"0"),
        (b"8 kN", b"-8 kN"),
        (b"8 kN", b"0 kN"),
    ],
)
async def test_invalid_inputs_never_generate_a_plausible_reaction(edit):
    p, m, f = await setup(RAW.replace(*edit))
    assert f.relations
    with pytest.raises((ArithmeticError, ValueError)):
        p.plan(**f.compile(GOOD))
    assert not m.promoted


@pytest.mark.parametrize(
    "edit",
    [
        ("simply supported", "fixed"),
        ("simply supported", "not simply supported"),
        ("a single", "a"),
        ("downward", "upward"),
        ("Neglect beam weight.", ""),
        ("Neglect", "Do not neglect"),
        ("Neglect", "Don't neglect"),
        ("Neglect", "Don’t neglect"),
        ("Neglect", "Ignore loads at the supports. Neglect"),
        ("Neglect", "Include a horizontal load. Neglect"),
        ("Neglect", "Compute without the left support. Neglect"),
        ("Neglect", "Use the beam mass. Neglect"),
        ("Neglect", "Include a 6 kip reaction at the entry. Neglect"),
        ("Neglect", "A torque acts midway. Neglect"),
        ("Neglect", "Swap the supports. Neglect"),
        ("Neglect", "Apply the minimum reaction. Neglect"),
        ("Neglect", "Include"),
        ("Neglect", "The loading is dynamic. Neglect"),
        ("Neglect", "Include a couple. Neglect"),
        ("Neglect", "The beam has an overhang. Neglect"),
        ("Neglect", "Combine with a uniform line load. Neglect"),
        ("Neglect", "Also consider one downward point load. Neglect"),
        ("Neglect", "Use a factor of 2. Neglect"),
        ("Neglect", "An additional 12 kN acts on the beam. Neglect"),
        ("upward reactions as positive magnitudes", "signed reactions"),
        ("upward reactions as positive magnitudes", "reactions"),
    ],
)
def test_method_needs_explicit_premises(edit):
    assert not stated(TEXT.replace(*edit))


def linked():
    text = TEXT.replace("loads.txt", "register.csv").replace(
        "report.csv", "report.csv, summary.md and span.txt"
    )
    data = {
        "/app/register.csv": (
            b"id,span [m],point_load [kN],distance_from_left [mm],revision,status,supersedes\n"
            b"R9,8,14,2000,R1,approved,\nR9,8,14,3000,R2,current,R1\n"
        )
    }
    program = dict(
        inputs=[
            dict(
                key=k,
                value=v,
                unit=u,
                sources=[dict(path="register.csv", field=k + " [" + u + "]", match={"id": "R9"})],
            )
            for k, v, u in (
                ("span", 8, "m"),
                ("point_load", 14, "kN"),
                ("distance_from_left", 2000, "mm"),
            )
        ],
        calculations=[
            dict(key="right_reaction", expression="point_load*distance_from_left/span", unit="kN"),
            dict(key="left_reaction", expression="point_load-right_reaction", unit="N"),
        ],
        outputs=[
            dict(
                path="report.csv",
                rows=[
                    ["ID", "Left reaction (N)", "Right reaction (kN)"],
                    ["R9", "{{left_reaction}}", "{{right_reaction}}"],
                ],
            ),
            dict(path="summary.md", text="Right {{right_reaction}} kN"),
            dict(path="span.txt", text="Span {{span}} m"),
        ],
    )
    return text, data, program


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "BCDE")
async def test_offset_revision_keeps_total_but_changes_both_reactions(policy):
    text, data, plan = linked()
    p, m = project(data, text, policy)
    p.plan(**plan)
    await p.first_save()
    check_before = p.physical(probe=True)
    assert complete(check_before) if policy != "B" else check_before == []
    assert m.files[CSV].endswith(b"R9,10500,3.5\n")
    await p.audit()
    if policy == "B":
        assert not p.relations and m.files[CSV].endswith(b"R9,10500,3.5\n")
        return
    assert len(p.relations) == 2 and complete(p.checks)
    assert p.facts["right_reaction"].magnitude == Fraction(21, 4)
    assert p.facts["left_reaction"].magnitude == 8750
    assert m.files[CSV].endswith(b"R9,8750,5.25\n")
    assert m.files["/app/summary.md"] == b"Right 5.25 kN\n"
    assert m.files["/app/span.txt"] == b"Span 8 m\n"
    assert set(p.changed) == {CSV, "/app/summary.md"}
    assert ("/app/span.txt" in p.regenerated) == (policy == "C")
    assert data["/app/register.csv"] == m.files["/app/register.csv"]


@pytest.mark.asyncio
async def test_unphysical_authority_change_prevents_repair():
    text, data, plan = linked()
    path = "/app/register.csv"
    data[path] = data[path].replace(b",3000,", b",9000,")
    p, m = project(data, text, "E")
    p.plan(**plan)
    await p.first_save()
    before = dict(p.saved)
    with pytest.raises(Regression, match="between the two supports"):
        await p.audit()
    assert p.saved == before and all(m.files[k] == v for k, v in before.items())
    assert p.facts["distance_from_left"].magnitude == 2000 and not p.repairs


@pytest.mark.parametrize(
    "problem",
    [
        "unit",
        "opposite",
        "wrapped",
        "origin",
        "incomplete",
        "duplicate",
        "renamed",
        "entity",
        "second",
        "axes",
        "malformed",
    ],
)
def test_actual_source_locators_must_correspond(problem):
    text, _, plan = linked()
    catalog = {t["key"]: t for t in plan["inputs"]}
    aliases = {k: k for k in catalog}
    columns = {"left": ("left reaction", "N")}
    assert bind_point(text, catalog, aliases, columns)
    item = catalog["distance_from_left"]
    loc = item["sources"][0]
    if problem == "unit":
        loc["field"] = "distance_from_left [kN]"
    if problem == "opposite":
        text += " Distance measured from the right support."
    if problem == "wrapped":
        text += " Measured from \n the right."
    if problem == "origin":
        text += " Origin at the right."
    if problem == "incomplete":
        del item["sources"]
    if problem == "duplicate":
        loc["field"] = "span"
    if problem == "renamed":
        loc["field"] = "value"
    if problem == "entity":
        loc["match"]["id"] = "R8"
    if problem == "second":
        item["sources"].append({**loc, "field": "distance_from_right"})
    if problem == "axes":
        loc["field"] = "x"
    if problem == "malformed":
        loc["match"] = None
    assert not bind_point(text, catalog, aliases, columns)


@pytest.mark.asyncio
@pytest.mark.parametrize("approve", [True, False])
async def test_separate_consent_is_required_for_a_method_change(approve):
    steps = [
        [call("fill_table", GOOD | {"left_reaction": "point_load/2"}, "first")],
        [call("approve_formula", {}, "yes")] if approve else "Cannot use that assumption.",
        "Finish.",
        "Done.",
    ]
    async with Model(steps) as model, server(model, "D") as url:
        runner = Evaluator({SRC: RAW.replace(b"1.4", b"2.8")}, TEXT, model, real_storage=True)
        await runner.run(url)
    assert "approve_formula" in [t["function"]["name"] for t in model.seen[1]["tools"]]
    assert LEFT in model.seen[1]["messages"][-1]["content"]
    if approve:
        assert runner.memory.files[CSV].endswith(b"R9,4000,4\n")
        assert runner.logs[-1]["method_updates"] == 1
    else:
        assert CSV not in runner.memory.files and not runner.memory.promoted

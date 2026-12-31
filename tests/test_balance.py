"""Synthetic signed load distributions and counterexamples. Forces positive up."""

from decimal import Decimal as D

import pytest

from axiom.checks import State
from axiom.checks.engineering import invariant
from axiom.forms import prepare
from axiom.project import complete
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_discipline import data

METHOD = "two_support_actions"
BASE = [2, 8, 3, 6, -1, -5, 4, -3, 1.5, 7, 5]
UNITS = {
    "line_from": "kN/m",
    "line_to": "kN/m",
    "point": "kN",
    "couple": "kN*m",
    "left": "kN",
    "right": "kN",
}


def checked(row, *, units=UNITS, **replace):
    raw, cols = data(METHOD, {"LC3": row}, units=units)
    task = dict(
        id_column="ID", applicable=True, frame="site", frame_column="frame", expected_ids=["LC3"]
    )
    task.update(replace)
    return invariant(raw, "/app/shifts.csv", METHOD, cols, **task)


@pytest.mark.parametrize(
    "row",
    [
        BASE,
        [102, 108, 103, 106, -1, -5, 104, -3, 1.5, 7, 5],
        [0, 6, 0, 6, -2, 2, 0, 0, 0, 2, -2],
        [0, 6, 0, 0, 0, 0, 12, -6, 0, -6, 12],
        [0, 6, 0, 0, 0, 0, 0, 0, 6, 1, -1],
        [0, 6, 0, 6, -2, -2, 0, 0, 0, 6, 6],
        [-3, 3, -3, 3, 0, -6, 0, 0, 0, 6, 12],
    ],
)
def test_reactions_for_signed_and_reversing_actions(row):
    checks = checked(row)
    assert complete(checks)
    assert {c.key.rsplit("/", 1)[1] for c in checks} >= {"vertical", "moment"}


@pytest.mark.parametrize(
    "bad,defect",
    [
        ([2, 8, 3, 6, -5, -1, 4, -3, 1.5, 7, 5], "moment"),
        ([2, 8, 3, 6, -1, -5, 4, -3, -1.5, 7, 5], "moment"),
        ([2, 8, 3, 6, -1, -5, 4, -3, 1.5, 5, 7], "moment"),
        ([2, 8, 3, 6, -1, -5, 3, -3, 1.5, 7, 5], "moment"),
        ([2, 8, 3, 6, -1, -5, 4, -3, 1.5, 5, 5], "vertical"),
        ([8, 2, 3, 6, -1, -5, 4, -3, 1.5, 7, 5], "range"),
        ([2, 2, 3, 6, -1, -5, 4, -3, 1.5, 7, 5], "range"),
        ([2, 8, 3, 3, -1, -5, 4, -3, 1.5, 7, 5], "range"),
        ([2, 8, 6, 3, -1, -5, 4, -3, 1.5, 7, 5], "range"),
    ],
)
def test_known_bad_opposes_forces_or_moments(bad, defect):
    checks = checked(bad)
    assert any(c.key.endswith("/" + defect) and c.state == State.FAIL for c in checks)
    assert not complete(checks)


def test_cross_units_frame_missing_positions_and_row_coverage():
    assert complete(
        checked([2, 8, 3, 6, -1, -5, 4000, -3000, 1.5, 7, 5], units={**UNITS, "at": "mm", "point": "N"})
    )
    assert not complete(checked(BASE, units={**UNITS, "at": "mm", "point": "N"}))
    assert not complete(checked(BASE, expected_ids=["LC3", "LC4"]))
    for options in (
        dict(frame=""),
        dict(frame="other"),
        dict(applicable=None),
        dict(truncated=True),
        dict(expected_ids=None),
    ):
        assert any(c.state == State.UNKNOWN for c in checked(BASE, **options))


BRIEF = """Read loads.txt.
For simply supported beam C19 use a uniform line load over the entire span.
Give the total force and the upward reactions as positive magnitudes.
Write report.csv as one row for C19:
ID,Total force (kN),Left reaction (N),Right reaction (kN)
"""
FILES = {"/app/loads.txt": b"line load: 450 N/m\nspan: 8400 mm\nrevision: LO2\nstatus: approved\n"}
GOOD = {
    "total_force": "line_load*span",
    "left_reaction": "total_force / 2",
    "right_reaction": "total_force - left_reaction",
}
MISSING = BRIEF.replace(" over the entire span", "")


async def setup(text=BRIEF, files=FILES):
    p, m = project(files, text, "E")
    f = await prepare(p.io, p.budget)
    assert f
    return f, p, m


@pytest.mark.asyncio
async def test_balanced_case_mixed_units_saved_reopened_and_source_confirmed():
    f, p, m = await setup()
    assert "assume_full_span" not in f.schema["function"]["parameters"]["properties"]
    p.plan(**f.compile(GOOD))
    await p.first_save(dependencies=f.versions)
    await p.audit()
    assert all(c.state == State.PASS for c in p.checks)
    assert len([c for c in p.checks if c.key.startswith("physical/")]) == 3
    assert p.facts["left_reaction"].value == D("1890")
    assert m.files["/app/report.csv"].endswith(b"C19,3.78,1890,1.89\n")
    assert not p.report()["unresolved"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"left_reaction": "total_force"},
        {"left_reaction": "total_force / 3"},
        {"right_reaction": "total_force"},
        {"total_force": "span*line_load/2"},
        {"right_reaction": "-left_reaction"},
    ],
)
async def test_reject_dimensionally_valid_nonphysical_schedules(change):
    f, p, m = await setup()
    with pytest.raises(ValueError, match="physical relation"):
        p.plan(**f.compile(GOOD | change))
    assert not m.promoted


@pytest.mark.asyncio
async def test_missing_extent_requires_explicit_assumption_or_a_different_method():
    f, p, m = await setup(MISSING)
    params = f.schema["function"]["parameters"]
    assert "assume_full_span" in params["required"]
    for bad in ({}, {"assume_full_span": False}, {"assume_full_span": "yes"}):
        with pytest.raises(ValueError, match="assumption"):
            f.compile(GOOD | bad)
    p.plan(**f.compile(GOOD | {"assume_full_span": True}))
    await p.first_save(dependencies=f.versions)
    await p.audit()
    assert "full span" in p.graph.nodes["calc/left_reaction"].assumptions[0]
    assert "full span" in f.receipt(p) and len(m.promoted) == 1


@pytest.mark.asyncio
async def test_report_assumption_even_when_model_forgets_to_mention_it():
    program = GOOD | {"assume_full_span": True}
    async with (
        Model([[call("fill_table", program, "save")], "Files saved."]) as model,
        server(model, "E") as url,
    ):
        ev = Evaluator(FILES, MISSING, model, real_storage=True)
        answer = await ev.run(url)
    assert "Assumption" in answer and "full span" in answer
    assert len(ev.memory.promoted) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        "A second point load acts as well.",
        "Include a moment at the end.",
        "The beam is on an incline.",
        "The supports are offset and there is an overhang.",
        "Also support self-weight.",
        "Use a triangular distribution.",
        "The load starts at the quarter point.",
        "A partial UDL acts.",
        "The line load acts only on the central segment.",
        "Consider a continuous beam.",
        "There is an intermediate bearing.",
        "Use negative reactions.",
        "Do not make assumptions.",
        "Use a non-uniform loading law instead.",
        "Calculate for a line load acting only on the middle third.",
        "Apply the line load to the first six feet.",
        "The load is restricted to the west edge.",
        "The supports have an imposed displacement.",
        "Give the force on each of the two separate spans.",
        "The load is applied from x = L/4 to x = L.",
        "The full span is not loaded.",
        "A second uniform load acts in the opposite direction.",
        "The load is not uniform.",
        "Use load factors to combine cases.",
    ],
)
async def test_no_automatic_simple_span_method_with_contradictions(extra):
    f, _, _ = await setup(MISSING + "\n" + extra)
    assert not f.relations and "assume_full_span" not in str(f.schema)


@pytest.mark.asyncio
async def test_unrelated_inputs_do_not_establish_a_uniform_reaction_law():
    for key in ("stiffness", "gradient", "dead spring"):
        f, _, _ = await setup(
            files={k: v.replace(b"line load", key.encode()) for k, v in FILES.items()}
        )
        assert not f.relations
    for s in (
        "fixed",
        "simply propped cantilever",
        "not simply supported",
        "fully fixed and simply supported",
    ):
        f, _, _ = await setup(BRIEF.replace("simply supported", s))
        assert not f.relations

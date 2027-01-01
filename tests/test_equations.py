"""The review must satisfy the supplied equation *before* display rounding."""

import json
from dataclasses import replace
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.arithmetic import balanced
from tests.simulator import Evaluator, Model, call, server
from tests.test_quantity_contract import accept, offer

SRC = "/app/rig.txt"
DEST = "/app/travel.txt"
DATA = {SRC: b"work: 100 J\nforce: 3 kN\n"}
EQUALITY = "work = force * x"
TASK = (
    "Read rig.txt. Solve for x using work = force * x. "
    "Write x in mm to travel.txt as a number and unit rounded to 2 decimal places."
)


def assert_only_result(mem, sources, line):
    assert {p: b for p, b in mem.files.items() if not p.startswith("/tmp/axiom-")} == {
        **sources,
        DEST: line,
    }
    scratch = {p: b for p, b in mem.files.items() if p.startswith("/tmp/axiom-")}
    assert len(scratch) == 2
    (record,) = (json.loads(b) for p, b in scratch.items() if p.endswith(".journal"))
    (item,) = record["files"]
    assert item["path"] == DEST and scratch[item["new"]] == line
    assert set(record["dependencies"]) == set(sources)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize(
    "relation",
    [
        EQUALITY,
        "x * force=work",
        "force*x = work",
        "work/x = force",
        "force = work / x",
        "x/(work/force) = 1",
        "work - force*x = 0*work",
        "0*work = x*force - work",
        "work + (-x)*force = work-work",
        "work + work = (+x*force) + work",
        "work - work = work + force * -(+x)",
        "work/(x*force + work) = 0.5",
        "x / force = work / force ** 2",
        "sqrt(work ** 2) / x = force",
        "x = work / force",
    ],
)
async def test_inverse_balance_with_rounding(policy, relation):
    q, mem = await offer(TASK.replace(EQUALITY, relation), DATA, policy)
    assert q and q.project.facts["result"].magnitude == Fraction(100, 3)
    row = json.loads(q.preview())
    assert row["basis"]["solve_for"] == "x"
    assert row["basis"]["equation"].replace(" ", "") == relation.replace(" ", "")
    assert row["line"] == "33.33 mm" and row["before_display"] == "1/30 m"
    assert q.spec.reduction.confirms(q.fields, "mm", Fraction(100, 3))
    assert not q.spec.reduction.confirms(q.fields, "mm", Fraction("33.33"))
    await accept(q)
    assert_only_result(mem, DATA, b"33.33 mm\n")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "verb",
    [
        "Find stroke from",
        "Solve for stroke using the equation",
        "Compute stroke given",
        "Determine stroke such that",
        "Calculate stroke in equation",
    ],
)
async def test_multiple_inputs_and_noncommutative_grouping(verb):
    task = (
        f"Using rig.txt and limits.txt, {verb} rate = force / (limit - stroke). "
        "Write the result in metres to travel.txt as a bare number."
    )
    data = {SRC: b"rate: 5 kN/m\nforce: 7500 N\n", "/app/limits.txt": b"limit: 400 cm\n"}
    q, mem = await offer(task, data)
    assert q and q.expected == b"2.5\n"
    await accept(q)
    assert_only_result(mem, data, b"2.5\n")


@pytest.mark.asyncio
async def test_verbatim_literal_and_negative_answer():
    text = TASK.replace(EQUALITY, "work = -x * force * 0.333333333333333333333333")
    q, _ = await offer(text, DATA)
    assert "0.333333333333333333333333" in q.spec.formula
    assert q.project.facts["result"].magnitude == -Fraction(100, 3) / Fraction(
        "0.333333333333333333333333"
    )
    assert q.expected == b"-100.00 mm\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "relation",
    [
        "work = force * x + x * force",
        "work - work = force * x - force * x",
        "work/x = work/x",
        "work = force * x**1",
        "work = force * sqrt(x)",
        "work = force * (X + x)",
        "work = force * X",
        "work == force*x",
        "work = force * x = work",
        "work >= force*x",
        "work + force = x",
        "work = x / force",
        "work = x*force + 0",
        "work = 0*x*force",
        "work * 0 = 0 / (x * force / work) * work",
        "0 = work/(force*x)",
        "work = x*force/0",
        "work = (x * force / 0) * 2",
        "work = force * x if safe",
        "sqrt(work) = force*x",
        "work = force * (x or 3)",
        "work = force * x + float(4)",
        "work = force * x.real",
        "work = force * x * True",
        "work = unknown * x",
        "work = x * 3",
        "work = force * x # optional",
        "work = force * x if clear else work",
        "work = force*x. Do not use the reading",
    ],
)
async def test_ambiguous_or_unsupported(relation):
    q, mem = await offer(TASK.replace(EQUALITY, relation), DATA)
    assert q is None and not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        b"work: 0 J\nforce: 0 kN\n",
        b"work: 12 J\nforce: 0 kN\n",
        b"work: 10 K\nforce: 8 kN\n",
        DATA[SRC] + b"x: 30 mm\n",
        DATA[SRC] + b"X: 30 mm\n",
        DATA[SRC] + b"force: 11 kN\n",
        DATA[SRC] + b"revision: Draft\n",
    ],
)
async def test_conflicting_or_singular_inputs(data):
    q, mem = await offer(TASK, {SRC: data})
    assert not q and not mem.promoted


@pytest.mark.parametrize(
    "left,right,answer,expected",
    [
        ("a", "x", "1", True),
        ("a", "x", "1.001", False),
        ("x-a", "a-a", "1", True),
        ("x", "a-a", "0", True),
        ("a*x", "0", "0", True),
        ("a+(x/2)", "a", "0", True),
        ("a", "a", "1", False),
        ("x", "a*x", "1", False),
        ("x-x", "a-a", "0", None),
        ("(a-a)*x", "0", "0", None),
        ("x*0", "a-a", "1", None),
        ("(a-a)/(x+a)", "0", "1", None),
        ("a/(x-a)", "0", "1", None),
        ("a/(x-a)", "1", "2", True),
        ("a+x*0", "1", "23", None),
        ("sqrt(x)", "a", "1", None),
        ("a**x", "1", "1", None),
        ("x**2", "a", "1", None),
    ],
)
def test_independent_uniqueness_and_balance(left, right, answer, expected):
    values = {"a": (Fraction(1), "1"), "x": (Fraction(answer), "1")}
    if expected is None:
        with pytest.raises(ValueError):
            balanced(left, right, values, "x")
    else:
        assert balanced(left, right, values, "x") is expected


@pytest.mark.asyncio
async def test_inverse_and_graph_agree_on_the_same_incorrect_conversion():
    q, _ = await offer(TASK, DATA)
    # A different right-hand side would round to the very same line.
    shifted = replace(q.spec.reduction, left="work * 1.00001")
    assert replace(q, spec=replace(q.spec, reduction=shifted)).verify(q.expected).state is State.FAIL
    bad = replace(q.spec.reduction, right="x / force")
    assert replace(q, spec=replace(q.spec, reduction=bad)).verify(q.expected).state is State.FAIL
    assert not shifted.confirms({**q.fields, "x": {}}, "mm", Fraction(100, 3))


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["save", "override", "changed", "silent"])
async def test_version_bound_approval(action):
    def first(request):
        if action == "changed":
            runner.backing_file(SRC).write_bytes(DATA[SRC].replace(b"100", b"120"))
        if action == "silent":
            return "Ready."
        return [call("show_tools" if action == "override" else "save_result", {}, "review")]

    def again(request):
        if action == "override":
            return [call("write_file", {"path": "travel.txt", "content": "100.00 mm\n"}, "override")]
        return "Hold."

    async with Model([first, again, "Done.", "Stop."]) as m, server(m, "D") as url:
        runner = Evaluator(dict(DATA), TASK, m, real_storage=True)
        await runner.run(url)
    assert [t["function"]["name"] for t in m.seen[0]["tools"]] == ["save_result", "show_tools"]
    if action == "save":
        assert runner.memory.files[DEST] == b"33.33 mm\n" and runner.logs[-1]["quantity_verified"]
    else:
        assert DEST not in runner.memory.files and not runner.memory.promoted

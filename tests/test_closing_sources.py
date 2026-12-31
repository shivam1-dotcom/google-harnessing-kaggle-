"""Use one consistent reading of every required primary in the closing window."""

import time
from collections import Counter

import pytest

from axiom.checks import State
from axiom.control import Budget, Exhausted
from tests.fixtures import beam
from tests.memory import project


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "kind,expected",
    [
        ("old", State.FAIL),
        ("clean", State.PASS),
        ("competing", State.UNKNOWN),
        ("incomplete", State.UNKNOWN),
        ("truncated", State.UNKNOWN),
    ],
)
async def test_source_decision_is_independent_of_which_required_input_is_read_first(
    policy, reverse, kind, expected
):
    files, text, plan = beam(clean=kind == "clean", ambiguous=kind == "competing")
    if kind == "incomplete":
        text = "Read extra.txt. " + text
    if reverse:
        plan["inputs"].reverse()
    p, mem = project(files, text, policy)
    p.plan(**plan)
    await p.first_save()
    before = dict(mem.files)
    mem.requests.clear()
    if kind == "truncated":
        read = mem.read_result

        async def short(path):
            data = await read(path)
            if path == "/app/a.csv":
                data["truncated"] = True
            return data

        mem.read_result = short
    p.budget = Budget(120, 200000, started=time.monotonic() - 112)
    await p.audit()
    assert p.budget.left < p.budget.reserve
    assert p.repairs == 0 and mem.files == before
    assert next(c.state for c in p.checks if c.key == "source/L") == expected
    assert Counter(k for op, k in mem.requests if op == "read" and k in files) == Counter(files.keys())


@pytest.mark.asyncio
async def test_mandatory_status_never_extends_the_absolute_deadline():
    files, text, plan = beam()
    p, mem = project(files, text)
    p.plan(**plan)
    await p.first_save()
    before = dict(mem.files)
    p.budget = Budget(120, 200000, started=time.monotonic() - 119.5)
    with pytest.raises(Exhausted):
        await p.audit()
    assert before == mem.files and p.repairs == 0 and not p.audit_complete

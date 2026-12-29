"""Formula approval is one separate decision on a fully constrained plan."""

from copy import deepcopy

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_amendment import FILES, PATH, amend, names, plan, propose, review
from tests.test_balance import BRIEF, GOOD, MISSING
from tests.test_balance import FILES as LOADS
from tests.test_balance import setup as load_form


def approval(ident="confirm", **args):
    return [call("approve_formula", args, ident)]


@pytest.mark.asyncio
async def test_general_proposal_needs_an_explicit_expression():
    ev, seen, m = await review([propose(), approval()])
    assert PATH not in ev.memory.files and not ev.memory.promoted
    assert m["approved_methods"] == m["confirmed_relations"] == m["method_updates"] == 0
    assert "acceleration*duration*duration/2" in seen[1]["messages"][-1]["content"]
    assert names(seen[1]) == {"revise_formula", "show_tools"}


@pytest.mark.asyncio
async def test_formula_change_runs_independent_source_audit():
    files = {"/app/data.txt": FILES["/app/data.txt"].replace(b"6 s", b"7 s")}
    ev, _, m = await review([propose(), amend()], files=files)
    assert ev.memory.files[PATH].strip() == b"98 m"
    assert len(ev.memory.promoted) == 2 and m["repairs"] == 1 and m["method_updates"] == 1


@pytest.mark.parametrize(
    "actions",
    [
        [approval()],
        [propose(), approval(expression="duration+duration")],
        [propose(), approval(path="escape.txt")],
        [propose(), approval(ident="begin")],
        [propose(), approval() + approval("duplicate")],
        [propose(), [call("show_tools", {}, "tools")], approval()],
    ],
)
@pytest.mark.asyncio
async def test_no_implicit_repair(actions):
    ev, _, m = await review(actions)
    assert not ev.memory.promoted and m["approved_methods"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "alternate", ["displacement", "acceleration*duration*duration", "other", "1/0"]
)
async def test_existing_independent_checks_cannot_be_overridden(alternate):
    data = plan()
    data["calculations"][0]["check"] = alternate
    ev, seen, _ = await review([[call("linked_outputs", data, "first")], approval()])
    assert "approve_formula" not in names(seen[1])
    assert "revise_formula" not in names(seen[1])
    assert not ev.memory.promoted


WRONG = {**GOOD, "left_reaction": "total_force"}


async def beam(brief, draft, *later, existing=None):
    scripts = [[call("fill_table", draft, "draft")], *later, "Finished.", "Reviewed.", "Finished."]
    src = deepcopy(LOADS)
    if existing is not None:
        src["/app/report.csv"] = existing
    async with Model(scripts) as m, server(m, "E") as url:
        ev = Evaluator(dict(src), brief, m, real_storage=True)
        text = await ev.run(url)
    assert all(ev.memory.files.get(k) == value for k, value in src.items())
    return ev, m.seen, text, ev.logs[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("conditional", [True, False])
async def test_one_force_fixed_holding_the_others_and_the_assumption(conditional):
    args = dict(WRONG)
    if conditional:
        args["assume_full_span"] = True
    e, seen, text, log = await beam(MISSING if conditional else BRIEF, args, approval())
    assert names(seen[1]) == {"fill_table", "approve_formula", "show_tools"}
    preview = seen[1]["messages"][-1]["content"]
    assert "left_reaction = line_load*span/2" in preview
    assert ("full span" in preview) == conditional
    assert ("full span" in text) == conditional
    assert e.memory.files["/app/report.csv"].endswith(b"C19,3.78,1890,1.89\n")
    assert len(e.memory.promoted) == 1
    assert log["approved_methods"] == log["method_updates"] == 1
    assert log["confirmed_relations"] == 3 and log["form_saved"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_args",
    [
        WRONG,
        {**WRONG, "assume_full_span": False},
        {**WRONG, "assume_full_span": "true"},
        {**WRONG, "assume_full_span": True, "right_reaction": "total_force"},
    ],
)
async def test_approval_cannot_supply_scope_or_cover_a_second_failed_check(request_args):
    ev, seen, _, log = await beam(MISSING, request_args, approval())
    assert "approve_formula" not in names(seen[1])
    assert not ev.memory.promoted and not log["approved_methods"]


@pytest.mark.asyncio
async def test_explicit_replan_and_abstention_are_preserved():
    for decision in ([], [[call("show_tools", {}, "more")], approval()]):
        ev, _, _, _ = await beam(BRIEF, WRONG, *decision)
        assert not ev.memory.promoted
    ev, seen, _, log = await beam(BRIEF, WRONG, [call("fill_table", GOOD, "manual")])
    assert "approve_formula" in names(seen[1])
    assert not log["approved_methods"] and len(ev.memory.promoted) == 1


@pytest.mark.asyncio
async def test_existing_file_still_wins():
    ev, _, _, log = await beam(BRIEF, WRONG, approval(), existing=b"protected\n")
    assert not ev.memory.promoted and not log["method_updates"]


@pytest.mark.asyncio
async def test_source_locks_and_bound_roles():
    f, p, _ = await load_form(MISSING)
    draft = {**WRONG, "assume_full_span": True}
    with pytest.raises(ValueError, match="physical relation") as rejected:
        p.plan(**f.compile(draft))
    exc = rejected.value
    assert f.replacement(draft, exc.check)
    assert not f.replacement(WRONG, exc.check)
    assert not f.replacement({**WRONG, "assume_full_span": False}, exc.check)
    f.versions.clear()
    assert not f.replacement(draft, exc.check)

"""Correction must be a new worker decision, never a write from a failed proposal."""

from copy import deepcopy
from dataclasses import replace

import pytest

from axiom.checks import State, result
from axiom.checks.ramps import bind_ramps
from axiom.repair import Amendment, RejectedMethod
from tests.simulator import Evaluator, Model, call, server

TEXT = (
    "A slider on a straight path starts from rest with constant acceleration. Find its displacement. "
    "Read data.txt. Save result.txt with the displacement in m."
)
FILES = {"/app/data.txt": b"duration: 6 s\nacceleration: 4 m/s2\nrevision: V4\nstatus: approved\n"}
PATH = "/app/result.txt"
GOOD = "acceleration*duration**2/2"
BAD = "duration*duration*acceleration"


def plan(expr=BAD):
    return dict(
        inputs=[
            dict(key=key, value=value, unit=unit, sources=[dict(path="data.txt", field=key)])
            for key, value, unit in [("duration", 6, "s"), ("acceleration", 4, "m/s2")]
        ],
        calculations=[dict(key="displacement", unit="m", expression=expr)],
        outputs=[dict(path="result.txt", text="{{displacement}} m")],
    )


def refusal(key="physical/displacement", state=State.FAIL, output=PATH):
    return RejectedMethod(
        result(key, state, outputs=(output,) if output else (), reason="physical relation")
    )


@pytest.mark.parametrize(
    "entry",
    [
        refusal("source/displacement"),
        refusal("physical/other"),
        refusal(output=""),
        refusal(state=State.UNKNOWN),
        refusal(state=State.PASS),
    ],
)
def test_only_bind_failed_physical_output(entry):
    assert Amendment.bind(plan(), entry) is None


def test_proposal_lifetime_and_single_field():
    initial = plan()
    pending = Amendment.bind(initial, refusal())
    initial["outputs"][0]["path"] = "unrequested.csv"
    assert pending.target == "displacement"
    edited = pending.amend(GOOD)
    assert edited == plan(GOOD)
    edited["inputs"][0]["value"] = 12
    assert pending.amend(GOOD) == plan(GOOD)
    for bad in ("", BAD, " " + BAD + " ", "0" * 513, None, 6):
        with pytest.raises(ValueError):
            pending.amend(bad)
    huge = plan()
    huge["outputs"][0]["text"] = "x" * 120001
    assert Amendment.bind(huge, refusal()) is None


async def review(steps, *, files=FILES, instruction=TEXT, policy="E"):
    script = [*deepcopy(steps), "Reviewed.", "Reviewed.", "Reviewed."]
    async with Model(script) as m, server(m, policy, injected={"AXIOM_INTERFACE": "full"}) as url:
        ev = Evaluator(files, instruction, m, real_storage=True)
        await ev.run(url)
    assert len(ev.completed) == 1
    assert all(ev.memory.files[k] == b for k, b in files.items())
    return ev, m.seen, ev.logs[-1]


def propose(expr=BAD):
    return [call("linked_outputs", plan(expr), "begin")]


def amend(expr=GOOD, ident="correct", **extra):
    return [call("revise_formula", dict(expression=expr, **extra), ident)]


def names(turn):
    return {d["function"]["name"] for d in turn["tools"]}


def present():
    program = plan()
    inputs = {item["key"]: item for item in program["inputs"]}
    (r,) = bind_ramps(TEXT, inputs, {k: k for k in inputs}, {"displacement": ("displacement", "m")})
    check = replace(refusal().check, evidence=tuple(k for _, k in r.factors))
    return Amendment.bind(program, RejectedMethod(check)), r


def test_suggestion_needs_bound_roles_before_reconsideration():
    pending, law = present()
    actual = deepcopy(pending.proposal)
    assert pending.suggestion((law,)) == "acceleration*duration*duration/2"
    assert pending.proposal == actual
    for variants in [
        (),
        (law, law),
        (replace(law, assumption="assume"),),
        (replace(law, target="velocity"),),
    ]:
        assert pending.suggestion(variants) is None
    assert replace(pending, check=replace(pending.check, evidence=())).suggestion((law,)) is None
    pending.proposal["calculations"][0]["assumptions"] = ["assume"]
    assert pending.suggestion((law,)) is None


@pytest.mark.parametrize(
    "sources",
    [
        [],
        None,
        {},
        [None],
        [dict(path="file")],
        [dict(field="duration")],
        [dict(path="file", field="time")],
        [dict(path="file", field="duration"), dict(path="file", field="offset")],
    ],
)
def test_method_advice_requires_the_same_reference(sources):
    pending, law = present()
    pending.proposal["inputs"][0]["sources"] = sources
    assert not pending.suggestion((law,))


@pytest.mark.asyncio
async def test_correction_is_optional_and_names_only_roles():
    earlier_data = plan("duration*acceleration*calibration")
    earlier_data["inputs"].append(
        dict(key="calibration", value=3, unit="s", sources=[dict(path="data.txt", field="calibration")])
    )
    earlier = [call("linked_outputs", earlier_data, "begin")]
    files = {"/app/data.txt": FILES["/app/data.txt"] + b"calibration: 3 s\n"}
    ev, seen, last = await review([earlier], files=files)
    options = {t["function"]["name"]: t["function"] for t in seen[1]["tools"]}
    shown = options["revise_formula"]["parameters"]["properties"]["expression"]["description"]
    assert "acceleration*duration*duration/2" in shown and "calibration" not in shown
    assert not ev.memory.promoted and last["method_updates"] == 0


@pytest.mark.asyncio
async def test_renamed_role_restores_ordinary_replanning():
    program = plan()
    program["inputs"][0]["sources"][0]["field"] = "time"
    ev, seen, last = await review([[call("linked_outputs", program, "begin")]])
    assert names(seen[0]) == names(seen[1])
    assert not ev.memory.promoted and last["method_rejections"] == 1


@pytest.mark.asyncio
async def test_corrected_by_second_call_reopens_whole_program():
    ev, seen, last = await review([propose(), amend()])
    assert len(ev.memory.promoted) == 1 and ev.memory.files[PATH].strip() == b"72 m"
    assert names(seen[1]) == {"approve_formula", "revise_formula", "show_tools"}
    assert names(seen[0]) == names(seen[2]) and "revise_formula" not in names(seen[0])
    assert "displacement" in seen[1]["messages"][-1]["content"]
    assert last["method_rejections"] == last["method_updates"] == last["method_attempts"] == 1
    assert last["confirmed_relations"] == 1 and last["check_failures"] == last["unknown_checks"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "requests",
    [
        [propose()],
        [propose(), amend(BAD)],
        [propose(), amend("duration")],
        [propose(), amend("2*" + BAD), amend("4*" + BAD, "again")],
        [propose(), amend(path="another.txt")],
        [propose(), amend(ident="begin")],
        [propose(), [call("show_tools", {}, "expand")], amend()],
        [propose(), amend("1/0")],
        [amend()],
    ],
)
async def test_rejection_alone_never_publishes(requests):
    ev, _, last = await review(requests)
    assert not ev.memory.promoted and PATH not in ev.memory.files
    assert last["method_updates"] == 0 and last["confirmed_relations"] == 0


@pytest.mark.asyncio
async def test_rejected_changes_do_not_destroy_an_existing_file():
    ev, _, last = await review([propose(), amend()], files={**FILES, PATH: b"preserved"})
    assert not ev.memory.promoted and last["method_updates"] == 0


@pytest.mark.asyncio
async def test_multiple_calls_preserve_original_tools_for_other_operations():
    ev, seen, last = await review([propose() + [call("read_file", dict(path="data.txt"), "read")]])
    assert not ev.memory.promoted and last["method_rejections"] == 1
    assert names(seen[1]) == names(seen[0])
    assert ("read", "/app/data.txt") in ev.memory.requests


@pytest.mark.asyncio
async def test_clean_formula_needs_no_revision():
    ev, seen, last = await review([propose(GOOD)])
    assert names(seen[1]) == names(seen[0])
    assert ev.memory.files[PATH].strip() == b"72 m"
    assert last["method_rejections"] == last["method_updates"] == 0
    assert last["confirmed_relations"] == 1


@pytest.mark.asyncio
async def test_equation_edit_still_obeys_superseding_input():
    ev, _, last = await review(
        [propose(), amend()], files={"/app/data.txt": FILES["/app/data.txt"].replace(b"6 s", b"8 s")}
    )
    assert ev.memory.files[PATH].strip() == b"128 m"
    assert len(ev.memory.promoted) == 2 and last["method_updates"] == 1
    assert last["repairs"] == 1 and last["confirmed_relations"] == 1

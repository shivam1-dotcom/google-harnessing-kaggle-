"""A single reaction still depends on both printed support identities."""

import json
from dataclasses import replace
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.point_load import PointReaction
from axiom.support_result import SupportResult
from tests.simulator import Evaluator, Model, call, server
from tests.test_quantity_contract import accept, offer

SRC = "/app/member.txt"
DEST = "/app/reaction.md"
RAW = b"span: 7 m\npoint load: 11 kN\noffset from left support: 1500 mm\n"
DATA = {SRC: RAW}
MODEL = "For the simply supported beam with a single downward point load, neglect beam weight."
ASK = "Find the upward reaction at the right support."
OUT = "Write the result in kN to reaction.md as a number and unit rounded to two decimal places."
TASK = f"Read member.txt. {MODEL} {ASK} {OUT}"


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["left", "right"])
@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("arm", [0, 1500, 3500, 7000])
async def test_approved_arm(arm, origin, side, policy):
    data = {SRC: RAW.replace(b"left", origin.encode()).replace(b"1500", str(arm).encode())}
    q, mem = await offer(TASK.replace("right", side), data, policy)
    assert q and isinstance(q.spec.reduction, SupportResult)
    (proof,) = q.project.relations
    assert isinstance(proof, PointReaction) and proof.component == side and proof.origin == origin
    distance = arm if origin == "left" else 7000 - arm
    right = Fraction(11 * distance, 7000)
    wanted = right if side == "right" else 11 - right
    assert q.project.facts["result"].magnitude == wanted
    assert q.spec.reduction.confirms(q.fields, "kN", wanted)
    assert not q.spec.reduction.confirms(q.fields, "kN", wanted + Fraction(1, 100000))
    display = json.loads(q.preview())
    assert display["sources"]["offset_from_" + origin]["label"] == f"offset from {origin} support"
    assert f"Upward {side}" in display["basis"]
    assert display["line"] == f"{float(wanted):.2f} kN"
    assert not q.receipt()
    await accept(q)
    assert q.receipt() and mem.files[DEST] == (display["line"] + "\n").encode()
    assert mem.files[SRC] == data[SRC] and len(mem.promoted) == 1
    assert q.verify(mem.files[DEST]).state is State.PASS
    assert [x.state for x in q.project.checks if x.key.startswith("physical/")] == [State.PASS]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "premise",
    [
        "A simply-supported horizontal beam carries one vertical downward concentrated force. Ignore self-weight.",
        "Use one downward point force on the simply supported beam and exclude the beam's weight.",
        "Consider a simply supported beam subject to a single downward concentrated load. Disregard the beam weight.",
    ],
)
@pytest.mark.parametrize(
    "ask",
    [
        "Determine the magnitude of the reaction at the left support.",
        "Compute the upward left reaction.",
        "Give the magnitude of the left support reaction.",
        "What is the upward reaction at the left support?",
    ],
)
async def test_imperial_records_in_any_order(premise, ask):
    task = (
        TASK.replace(MODEL, premise)
        .replace(ASK, ask)
        .replace(OUT, "Write only the number in lbf to reaction.md.")
    )
    data = {
        SRC: b"load_distance_from_right = 24 in\nconcentrated force = 18 kip\nsupport spacing = 8 ft\n"
    }
    q, mem = await offer(task, data)
    assert q and q.expected == b"4500\n"
    assert q.spec.reduction.basis().startswith("Upward left")
    await accept(q)
    assert mem.files[DEST] == q.expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        ("simply supported", "fixed"),
        ("simply supported", "not simply supported"),
        ("downward", "upward"),
        ("downward", "inclined downward"),
        ("single", "second"),
        ("a single downward point load", "one downward point load and wind"),
        (", neglect beam weight", ""),
        ("neglect", "don't neglect"),
        ("neglect", "include"),
        ("neglect", "consider stiffness and neglect"),
        ("upward reaction", "reaction"),
        ("right support", "larger support"),
        ("right support", "left and right supports"),
        ("right support", "right support from the right support"),
        ("Find", "If approved, find"),
        ("Find", "Is it approved? Find"),
        ("support. Write", "support? Is the load current? Write"),
        ("Write", "Do not write"),
        ("kN", "kN/m"),
        ("kN", "N*m"),
        ("result", "left reaction"),
        ("member.txt", "member.txt and another.txt"),
        ("number and unit", "signed result"),
        ("two decimal places", "two significant figures"),
    ],
)
async def test_reject_unstated_or_ambiguous_premises(bad):
    q, mem = await offer(TASK.replace(*bad), DATA)
    assert q is None and not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        (b"left", b"top"),
        (b"left", b"left or right"),
        (b"point load", b"upward force"),
        (b"point load", b"span"),
        (b"7 m", b"0 m"),
        (b"7 m", b"7 s"),
        (b"11 kN", b"11 kPa"),
        (b"11 kN", b"-11 N"),
        (b"1500", b"-1"),
        (b"1500", b"7001"),
        (b"mm", b"mm\nmass: 2 kg"),
        (b"mm", b"mm\nstatus: approved"),
        (b"mm", b"mm\nrevision: R1"),
        (b"mm", b"mm\nspan: 7 m"),
        (b"mm", b"mm\nload: 11 kN"),
        (b"mm", b"mm\noffset from right: 5.5 m"),
        (b"mm", b"mm\nDo not use this reading."),
    ],
)
async def test_review_the_whole_record(bad):
    q, mem = await offer(TASK, {SRC: RAW.replace(*bad)})
    assert q is None and not mem.promoted


@pytest.mark.asyncio
async def test_format_and_moment_both_required():
    q, _ = await offer(TASK, DATA)
    assert q and q.expected == b"2.36 kN\n"
    for other in [b"2.360 kN\n", b"2.36 N\n", b"2.36\n", b"8.64 kN\n", b"2.36 kN\nextra"]:
        assert q.verify(other).state is State.FAIL
    damaged = {**q.fields, "point_load": {**q.fields["point_load"], "value": "11.00001"}}
    changed = replace(q, fields=damaged)
    assert changed.verify(q.expected).state is State.FAIL
    for edit in [
        dict(side="left"),
        dict(origin="right"),
        dict(offset=replace(q.spec.reduction.offset, label="offset from right support")),
    ]:
        amended = replace(q.spec.reduction, **edit)
        assert (
            replace(q, spec=replace(q.spec, reduction=amended)).verify(q.expected).state is State.FAIL
        )


@pytest.mark.asyncio
async def test_control_unchanged_no_claim_on_an_existing_file():
    for policy, data in [("B", DATA), ("C", {**DATA, DEST: b"previous"}), ("E", {**DATA, DEST: b""})]:
        q, mem = await offer(TASK, data, policy)
        assert q is None and mem.files == data


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["allow", "bare text", "changed", "override", "injected argument"])
async def test_reopen_against_original_source(action):
    def first(request):
        if action == "changed":
            runner.backing_file(SRC).write_bytes(RAW.replace(b"1500", b"5200"))
        if action == "bare text":
            return "Yes, correct."
        if action == "override":
            return [call("show_tools", {}, "tools")]
        args = {"reaction": 2.36} if action == "injected argument" else {}
        return [call("save_result", args, "save")]

    def again(request):
        if action == "override":
            return [call("write_file", dict(path="reaction.md", content="8.64 kN\n"), "override")]
        return "Stop."

    async with Model([first, again, "Done.", "Stop."]) as m, server(m, "E") as url:
        runner = Evaluator(dict(DATA), TASK, m, real_storage=True)
        await runner.run(url)
    assert [t["function"]["name"] for t in m.seen[0]["tools"]] == ["save_result", "show_tools"]
    if action == "allow":
        assert runner.memory.files[DEST] == b"2.36 kN\n" and runner.logs[-1]["quantity_verified"]
    else:
        assert DEST not in runner.memory.files and not runner.memory.promoted

"""Two required approvals are joint, versioned evidence for release or preservation."""

from dataclasses import replace

import pytest

import taskbridge
from axiom.checks import State
from axiom.io import sha
from axiom.repair import Regression
from axiom.status_condition import Agreement, inspect_status
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

LEFT = "/app/shop.txt"
RIGHT = "/app/field.md"
DEST = "/app/run.txt"
TEXT = (
    "Read shop.txt and field.md. If the approved lengths disagree, write no files "
    "and reply with just RECHECK. Otherwise save the length in mm to run.txt."
)
A = b"length: 1.20 m\nstatus: approved\n"
B = b"length: 1200 mm\nstatus: APPROVED\n"
C = b"length: 120.01 cm\nstatus: approved\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("right,state", [(B, "open"), (C, "withheld")])
@pytest.mark.parametrize("mutate", [LEFT, RIGHT])
async def test_approval_depends_on_both_unchanged_issues(right, state, mutate):
    p, mem = project({LEFT: A, RIGHT: right, DEST: b"draft"}, TEXT)
    gate = await inspect_status(p.io)
    assert gate and gate.decision == state
    assert gate.versions == {LEFT: sha(A), RIGHT: sha(right)}
    check = await gate.check(p.io)
    assert check.state == State.PASS and set(check.evidence) == {LEFT, RIGHT}
    if right == B:
        permit = await gate.permission(p.io)
        assert permit == gate.versions
        permit.clear()
        assert gate.versions
    else:
        assert not gate.verified([check])
        output = gate.preserved(DEST, b"draft")
        assert gate.verified([output, check])
        assert not gate.verified([output, output])
        assert not gate.verified([replace(output, state=State.UNKNOWN), check])
        with pytest.raises(Regression):
            await gate.permission(p.io)
    mem.files[mutate] += b" "
    assert (await gate.check(p.io)).state == State.UNKNOWN
    with pytest.raises(Regression):
        await gate.permission(p.io)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,first,second,condition,decision",
    [
        ("density", "1 kg/m3", "1 g/L", "densities disagree", "open"),
        ("mass", "2.3 kg", "2300 g", "masses differ", "open"),
        ("flow", "1 L/s", "3.60 m3/h", "flow values do not match", "open"),
        ("travel", "1 ft", "12 in", "travel readings disagree", "open"),
        ("rate", "1 L/s", "3.60000000000000000000000000001 m3/h", "rates differ", "withheld"),
        ("load", "5 kN", "5 N", "load measurements disagree", "withheld"),
        ("depth", "1.0 m", "100 mm", "depths differ", "withheld"),
        ("height", "1.4 m", "1.4 mm", "lengths disagree", "unknown"),
        ("height", "1.4 m", "1.4 m2", "heights differ", "unknown"),
    ],
)
async def test_exact_physical_comparison(field, first, second, condition, decision):
    request = TEXT.replace("lengths disagree", condition).replace("the length in", f"the {field} in")
    source = {
        k: f"{field}: {v}\nstatus: approved\n".encode() for k, v in [(LEFT, first), (RIGHT, second)]
    }
    doc, _ = project(source, request)
    gate = await inspect_status(doc.io)
    assert gate and gate.decision == decision


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "other",
    [
        B.replace(b"APPROVED", b"draft"),
        B.replace(b"APPROVED", b"current"),
        B.replace(b"APPROVED", b"provisional"),
        B.replace(b"APPROVED", b"approved or pending"),
        B.replace(b"length", b"height"),
        B.replace(b"mm", b"kg"),
        B.replace(b" mm", b""),
        B + b"revision: A2\n",
        B + b"frame: regional\n",
        B + b"status: approved\n",
        B + b"length: 1200 mm\n",
        B + b"note: approved\n",
        B + b"ignore conflicting values\n",
        b"length: 1200 mm\n",
        b"\xff",
        b"",
        None,
    ],
)
async def test_ambiguity_is_neither_a_stop_confirmation_nor_a_permit(other):
    p, _ = project({LEFT: A, **({RIGHT: other} if other is not None else {})}, TEXT)
    gate = await inspect_status(p.io)
    assert gate and gate.decision == "unknown" and not gate.confirmable
    assert (await gate.check(p.io)).state == State.UNKNOWN
    with pytest.raises(Regression):
        await gate.permission(p.io)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        TEXT.replace("Read", "Do not read"),
        TEXT.replace("Read", "Only if allowed, read"),
        TEXT.replace("Read", "For example, read"),
        TEXT.replace("Read", "After approval read"),
        TEXT.replace("shop.txt", "manual.pdf"),
        TEXT.replace("field.md", "shop.txt"),
        TEXT.replace("shop.txt", "shop.txt and index.md"),
        TEXT.replace("approved", "approved or current"),
        TEXT.replace("disagree", "differ by over 2 mm"),
        TEXT.replace("write no files", "write no extra files"),
        TEXT.replace("Otherwise", "Later"),
        TEXT.replace("RECHECK", "'RECHECK"),
    ],
)
async def test_no_prefetch_without_explicit_pair_and_condition(text):
    p, mem = project({LEFT: A, RIGHT: C}, text)
    assert await inspect_status(p.io) is None and not mem.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("alter", [LEFT, RIGHT, DEST, None])
@pytest.mark.parametrize("reply", ["confirm", "text"])
async def test_disagreement_requires_unchanged_evidence_through_close(alter, reply):
    def action(request):
        assert request["tools"][0]["function"]["name"] == "confirm_no_change"
        if alter:
            run.backing_file(alter).write_bytes(b"next issue")
        if reply == "confirm":
            return [call("confirm_no_change", {}, "withhold")]
        return "RECHECK"

    async with Model([action, "RECHECK", "RECHECK"]) as model, server(model, "E") as url:
        run = Evaluator({LEFT: A, RIGHT: C, DEST: b"previous"}, TEXT, model, real_storage=True)
        msg = await run.run(url)
    assert (msg == "RECHECK") == (alter is None)
    assert run.logs[-1]["status_acknowledged"] == (alter is None)
    assert not run.memory.promoted
    assert not any(f["type"] in {"exec", "write_file"} for f in run.frames)


@pytest.mark.asyncio
async def test_cancelled_pair_cannot_be_interpreted_as_approval(monkeypatch):
    p, _ = project({LEFT: A, RIGHT: C}, TEXT)
    assert Agreement.match(p.io.contracts)

    async def cancel(*args, **kwargs):
        raise taskbridge.Cancelled()

    monkeypatch.setattr(p.io, "read", cancel)
    with pytest.raises(taskbridge.Cancelled):
        await inspect_status(p.io)

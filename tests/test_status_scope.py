"""Refuse inferred file conditions. A constraint cannot grant permission to read."""

import pytest

import taskbridge
from axiom.repair import Regression
from axiom.status_condition import Rule, inspect_status
from tests.memory import project

SOURCE = "/app/test.md"
DEST = "/app/calculated.txt"
BASE = (
    "Use test.md. When the record status is revoked, write no files and answer with the word 'WAIT'. "
    "Otherwise, save the value in calculated.txt."
)
SOURCE_BYTES = b"level: 75 mm\nstatus: revoked\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "before",
    [
        BASE.replace("Use", "Never use"),
        BASE.replace("Use", "Only if authorized, use"),
        BASE.replace("Use", "For example, use"),
        BASE.replace("Use", "If approved use"),
        BASE.replace("Use test.md", "Use test.md and second.md"),
        BASE.replace("test.md", "test.pdf"),
        BASE.replace("When", "The example says when"),
        BASE.replace("revoked", "revoked or draft"),
        BASE.replace("revoked", "not yet known"),
        BASE.replace("write no files", "write no extra files"),
        BASE.replace("write no files", "do not change input files"),
        BASE.replace("revoked", "approved"),
        BASE.replace("Otherwise", "Later"),
        BASE.replace("test.md.", "test.md. Do not use this file."),
        BASE.replace("Otherwise,", "Otherwise, if allowed read gate.md and"),
        BASE.replace("'WAIT'", "'WAIT"),
        BASE.replace("calculated.txt", "test.md"),
    ],
)
async def test_wrong_scope_refuses_before_any_read(before):
    p, mem = project({SOURCE: SOURCE_BYTES}, before)
    assert await inspect_status(p.io) is None and not mem.requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changed",
    [
        b"level: 75 mm\n",
        b"status: revoked\n",
        b"status: \nlevel: 75 m\n",
        b"level: 75 m\nstatus: approved\nstatus: approved\n",
        b"level: 7 m\nstatus: approved\nRelease on condition\n",
        b"level: 7 m\nstatus: final\nwarning: pending review\n",
        b"level: 7 m\nstatus: for review\n",
        b"level: 7 m\nstatus: withdrawn\n",
        b"level: 7 m\nstatus: revoked and approved\n",
        b"level: 7 m\nstatus: revoked\n\xff",
        b"x" * 16001,
        b"",
        None,
    ],
)
async def test_uncertain_approval_never_allows_a_write(changed):
    p, _ = project({SOURCE: changed} if changed is not None else {}, BASE)
    gate = await inspect_status(p.io)
    assert gate and gate.blocked and gate.decision == "unknown"
    with pytest.raises(Regression):
        await gate.permission(p.io)
    assert (await gate.check(p.io)).state == "UNKNOWN"


@pytest.mark.asyncio
@pytest.mark.parametrize("status,blocked", [("revoked", True), ("current", False), ("approved", False)])
async def test_each_measurement_follows_the_matching_document_status(status, blocked):
    raw = b"force: 2.4 kN\nstroke: 3 mm\nstatus = " + status.upper().encode()
    p, mem = project({SOURCE: raw, DEST: b"draft"}, BASE)
    gate = await inspect_status(p.io)
    assert gate and gate.blocked == blocked and gate.rule.word == "WAIT"
    assert (await gate.check(p.io)).state == "PASS"
    if not blocked:
        assert await gate.permission(p.io) == {SOURCE: gate.version}
    mem.files[SOURCE] = raw + b" "
    assert (await gate.check(p.io)).state == "UNKNOWN"
    with pytest.raises(Regression):
        await gate.permission(p.io)


@pytest.mark.asyncio
async def test_same_named_file_with_a_new_instruction_cannot_inherit_the_decision():
    p, _ = project({SOURCE: SOURCE_BYTES.replace(b"revoked", b"approved")}, BASE)
    gate = await inspect_status(p.io)
    p.io.contracts.instruction += " Never write files."
    assert not await gate.current(p.io)
    with pytest.raises(Regression):
        await gate.permission(p.io)


@pytest.mark.asyncio
async def test_read_cancellation_propagates(monkeypatch):
    p, _ = project({SOURCE: SOURCE_BYTES}, BASE)
    assert Rule.match(p.io.contracts)

    async def halt(_):
        raise taskbridge.Cancelled()

    monkeypatch.setattr(p.io, "read", halt)
    with pytest.raises(taskbridge.Cancelled):
        await inspect_status(p.io)

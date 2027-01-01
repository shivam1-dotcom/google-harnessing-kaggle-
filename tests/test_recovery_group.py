"""A late file edit is different from a damaged read or an interrupted copy."""

import pytest

from axiom.repair import Regression
from taskbridge import TaskError
from tests.fixtures import beam
from tests.memory import project

AFFECTED = ("/app/calculation.csv", "/app/memo.md", "/app/schedule.xlsx")
EXTERNAL = b"owner's intervening edit"


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", "CDE")
@pytest.mark.parametrize("edited", AFFECTED)
@pytest.mark.parametrize("event", ["overwrite", "remove", "lost reply"])
async def test_claim_an_incomplete_restore_and_preserve_edits(arm, edited, event):
    files, text, plan = beam()
    p, mem = project(files, text, arm)
    p.plan(**plan)
    await p.first_save()
    earlier = dict(p.saved)
    assert set(p.graph.outputs("L")) == set(AFFECTED)
    assert p.facts["L"].value == 6
    now = mem.exec

    async def after_edit(command, timeout_sec=120):
        reply = await now(command, timeout_sec)
        if mem.step == 2:
            assert reply["exit_code"] == 0
            assert all(mem.files[path] != earlier[path] for path in AFFECTED)
            if event == "remove":
                mem.files.pop(edited)
            else:
                mem.files[edited] = EXTERNAL
            if event == "lost reply":
                raise TaskError("interrupted response")
        return reply

    mem.exec = after_edit
    with pytest.raises(Regression, match="unconfirmed restoration"):
        await p.audit()
    assert mem.step == 3
    assert mem.files.get(edited) == (None if event == "remove" else EXTERNAL)
    assert all(mem.files[path] == raw for path, raw in earlier.items() if path != edited)
    assert all(mem.files[path] == raw for path, raw in files.items())
    assert not p.audit_complete and not p.repairs
    assert p.saved == earlier and p.facts["L"].value == 6
    assert p.tx.rollbacks == 0 and p.tx.journal[-1]["status"] == "recovery required"
    # A last-confirmed version remains available for detecting the edit.
    assert not p.changed and not p.graph.stale


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["read", "interrupted", "no reply"])
@pytest.mark.parametrize("which", [0, 1, 2])
async def test_all_acknowledged_changes_can_be_undone(mode, which):
    files, text, plan = beam()
    p, mem = project(files, text, "E")
    p.plan(**plan)
    await p.first_save()
    prior = dict(p.saved)
    now = mem.exec
    if mode == "interrupted":
        mem.fail_index = (2, which)
    elif mode == "read":
        mem.corrupt = (2, which)
    else:

        async def lost(command, timeout_sec=120):
            reply = await now(command, timeout_sec)
            if mem.step == 2:
                assert mem.files[AFFECTED[which]] != prior[AFFECTED[which]]
                raise TaskError("response lost")
            return reply

        mem.exec = lost
    with pytest.raises((Regression, TaskError)):
        await p.audit()
    assert mem.step == 3 and p.tx.journal[-1]["status"] == "restored"
    assert p.tx.rollbacks == 1 and p.saved == prior
    assert all(mem.files[path] == raw for path, raw in prior.items())
    assert not p.audit_complete and not p.repairs and not p.changed

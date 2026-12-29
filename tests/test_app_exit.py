"""Application evidence must survive another independent read at handoff."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from axiom.apps import read_limits
from axiom.checks import State
from tests.test_app_guards import ARGS, READ, build, preview


@pytest.mark.parametrize(
    ("instruction", "expected"),
    [
        ("Call desk/get_record at most 3 times.", {"desk/get_record": 3}),
        ("Use get_record only twice, read get_record once.", {"get_record": 1}),
        ("Query the tool 'GET_RECORD' exactly three times.", {"get_record": 3}),
        ("Read get_record at least 5 times.", {}),
        ("Do not edit phase one.", {}),
    ],
)
def test_explicit_read_caps(instruction, expected):
    assert read_limits(instruction) == expected


async def ready():
    apps, client = build()
    client.ack = True
    token = await preview(apps)
    assert (await apps.commit(token))["state"] == "target seen after change"
    assert client.updates == 1
    return apps, client, token


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        [],
        {"stage": "closed"},
        {"record": "B17", "stage": "closed"},
        {**ARGS, "stage": True},
        [ARGS, ARGS],
        [ARGS, {**ARGS, "stage": "draft"}],
        {**ARGS, "stage": "active"},
        {"record": "A77", "other": {"stage": "closed"}},
    ],
)
async def test_disappeared_changed_or_conflicting_record(value):
    apps, client, token = await ready()
    client.state = value
    (check,) = await apps.final_checks(1)
    assert check.state == State.UNKNOWN and check.outputs == (token,)
    assert token in apps.graph.stale
    assert apps.summary()[0]["state"] == "uncertain"
    with pytest.raises(ValueError):
        await apps.commit(token)
    client.state = ARGS.copy()
    client.text_only = True
    (check,) = await apps.final_checks(1)
    assert check.state == State.PASS and token not in apps.graph.stale
    assert check.evidence == (apps.actions[token].query,)
    assert apps.graph.descendants(check.evidence[0]) == {token}
    assert client.updates == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault", ["no_time", "cancelled", "timeout", "invalid", "prohibited", "condition"]
)
async def test_unavailable_recheck_does_not_restore_a_positive(fault):
    apps, client, token = await ready()
    apps.session = SimpleNamespace(cancelled=asyncio.Event())
    probes = []

    async def before(name, args):
        probes.append(name)
        if fault == "timeout":
            await asyncio.Event().wait()
        return None

    async def forbidden(key):
        raise ValueError("file condition changed")

    client.call_tool = before
    if fault == "prohibited":
        apps.denied.add("get_record")
    if fault == "condition":
        apps.check_conditions = forbidden
    if fault == "cancelled":
        apps.session.cancelled.set()
    (check,) = await asyncio.wait_for(apps.final_checks(0 if fault == "no_time" else 0.05), 2)
    assert check.state == State.UNKNOWN and token in apps.graph.stale
    assert probes == (["get_record"] if fault in {"timeout", "invalid"} else [])
    assert apps.query_counts["get_record"] == 3 + len(probes)
    assert client.updates == 1


@pytest.mark.asyncio
async def test_external_task_cancellation_propagates_after_invalidation():
    apps, client, token = await ready()
    here = asyncio.Event()

    async def pending(name, args):
        here.set()
        await asyncio.Event().wait()

    client.call_tool = pending
    active = asyncio.create_task(apps.final_checks(4))
    await asyncio.wait_for(here.wait(), 2)
    active.cancel()
    with pytest.raises(asyncio.CancelledError):
        await active
    assert token in apps.graph.stale and client.updates == 1
    assert apps.summary()[0]["state"] == "uncertain"


@pytest.mark.asyncio
@pytest.mark.parametrize("bounded", ["get_record", "desk/get_record"])
async def test_capped_read_cannot_confirm_stale_state(bounded):
    apps, client, token = await ready()
    apps.limits = {bounded: 3}
    (status,) = await apps.final_checks(1)
    assert status.state == State.UNKNOWN and token in apps.graph.stale
    assert apps.query_counts[bounded] == 3 and not apps.rechecks
    assert client.updates == 1


@pytest.mark.asyncio
async def test_no_update_if_immediate_readback_would_exhaust_allowance():
    apps, client = build()
    apps.limits = {"desk/get_record": 2}
    token = await preview(apps)
    with pytest.raises(ValueError, match="limit"):
        await apps.commit(token)
    assert not client.updates and apps.query_counts["get_record"] == 2
    assert (await apps.final_checks(1))[0].state == State.UNKNOWN
    assert apps.rechecks == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [True, False])
async def test_each_query_read_once_and_only_one_drifted_target(shared):
    apps, client = build()
    apps.catalog["desk/get_record"]["inputSchema"]["required"] = []
    rows = {"A77": "draft", "B77": "draft", "C77": "reserved"}
    received = []

    async def service(name, args):
        received.append((name, args.copy()))
        if name == "update_record":
            rows[args["record"]] = args["stage"]
            return {"structuredContent": {"receipt": True}}
        assert name == "get_record"
        return {
            "structuredContent": [
                {"record": k, "stage": v} for k, v in rows.items() if not args or k == args["record"]
            ]
        }

    client.call_tool = service
    tokens = []
    for name in ("A77", "B77"):
        q = {"tool": READ["tool"], "arguments": {} if shared else {"record": name}}
        data = await apps.preview("desk/update_record", dict(ARGS, record=name), q, name)
        tokens.append(data["preview_id"])
        assert (await apps.commit(tokens[-1]))["state"] == "target seen after change"
    n = len(received)
    rows["B77"] = "draft"
    checks = await apps.final_checks(1)
    assert [c.state for c in checks] == [State.PASS, State.UNKNOWN]
    assert apps.graph.stale == {tokens[1]}
    assert (checks[0].evidence == checks[1].evidence) is shared
    assert apps.rechecks == len(received) - n == (1 if shared else 2)
    assert [v for key, v in received if key == "update_record"] == [ARGS, dict(ARGS, record="B77")]
    assert rows["C77"] == "reserved"


@pytest.mark.asyncio
async def test_reserve_exhaustion_clears_confirmed_state_without_a_call():
    from harness import Worker

    apps, client, token = await ready()
    runner = SimpleNamespace(
        session=SimpleNamespace(cancelled=asyncio.Event()),
        audit_pending=True,
        exit_reviews=0,
        budget=SimpleNamespace(left=0.01, seconds=60, reserve=1),
        faults=[],
        apps=apps,
        checks=await apps.final_checks(1),
        closing=lambda message: message,
    )
    assert runner.checks[0].state == State.PASS
    assert await Worker.settle(runner, "out of time") == "out of time"
    assert token in apps.graph.stale and runner.checks[0].state == State.UNKNOWN
    assert len(runner.checks) == 1 and apps.rechecks == 1 and client.updates == 1

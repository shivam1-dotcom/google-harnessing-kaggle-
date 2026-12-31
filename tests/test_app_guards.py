"""Agent action races and otherwise plausible but misleading readbacks."""

import asyncio
import json

import pytest

from axiom.apps import Applications

ARGS = {"record": "A77", "stage": "closed"}
READ = {"tool": "desk/get_record", "arguments": {"record": "A77"}}


class Desk:
    def __init__(self):
        self.before = {"record": "A77", "stage": "draft"}
        self.state = self.before.copy()
        self.updates = 0
        self.delay = False
        self.text_only = False
        self.ack = False

    async def call_tool(self, name, arguments):
        if self.delay:
            await asyncio.sleep(0)
        if name == "update_record":
            self.updates += 1
            if self.ack:
                self.state = arguments.copy()
            raise TimeoutError()
        assert name == "get_record"
        if self.text_only:
            return {"content": [{"type": "text", "text": json.dumps(self.state)}]}
        return {"structuredContent": self.state}


def build():
    client = Desk()
    apps = Applications(None)
    apps.clients["desk"] = client
    apps.catalog = {
        "desk/" + name: dict(
            name=name,
            inputSchema={
                "type": "object",
                "properties": {k: {"type": "string"} for k in keys},
                "required": keys,
                "additionalProperties": False,
            },
        )
        for name, keys in [("get_record", ["record"]), ("update_record", ["record", "stage"])]
    }
    return apps, client


async def preview(apps, body=None, read=None):
    info = await apps.preview("desk/update_record", body or ARGS.copy(), read or READ, "A77")
    return info["preview_id"]


@pytest.mark.asyncio
async def test_two_previews_cannot_replay_an_uncertain_operation():
    apps, client = build()
    one = await preview(apps)
    two = await preview(apps, {**ARGS, "stage": "closed with memo"})
    assert (await apps.commit(one))["state"] == "uncertain"
    with pytest.raises(ValueError):
        await apps.commit(two)
    assert client.updates == 1


@pytest.mark.asyncio
async def test_concurrent_commits_have_one_winner():
    apps, client = build()
    token = await preview(apps)
    client.delay = True
    results = await asyncio.gather(apps.commit(token), apps.commit(token), return_exceptions=True)
    assert client.updates == 1 and sum(isinstance(r, ValueError) for r in results) == 1


@pytest.mark.asyncio
async def test_app_can_reconcile_an_eventually_visible_commit_from_json_text():
    apps, client = build()
    client.text_only = True
    token = await preview(apps)
    assert (await apps.commit(token))["state"] == "uncertain"
    client.state = ARGS.copy()
    data = await apps.read(**READ)
    assert data["data"] == ARGS
    assert apps.summary()[0]["state"] == "target seen after change"
    with pytest.raises(ValueError):
        await apps.commit(token)
    assert client.updates == 1


@pytest.mark.asyncio
async def test_duplicate_targets_inconsistent_state_never_clears_action():
    apps, client = build()
    token = await preview(apps)
    await apps.commit(token)
    client.state = [ARGS.copy(), client.before.copy()]
    await apps.read(**READ)
    assert apps.summary()[0]["state"] == "uncertain"


@pytest.mark.asyncio
async def test_changed_target_after_an_initial_success_becomes_unconfirmed():
    apps, client = build()
    client.ack = True
    token = await preview(apps)
    assert (await apps.commit(token))["state"] == "target seen after change"
    client.state = client.before
    await apps.read(**READ)
    assert apps.summary()[0]["state"] == "uncertain"


@pytest.mark.asyncio
async def test_matching_a_different_field_cannot_authorize_a_different_record():
    apps, client = build()
    client.state = {"record": "Z01", "manager": "A77"}
    with pytest.raises(ValueError):
        await preview(apps)
    assert not apps.actions and client.updates == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"record": "A77"}, {**ARGS, "stage": 1}, {**ARGS, "hidden": True}])
async def test_validate_schema_before_the_mutation_is_queued(body):
    apps, client = build()
    with pytest.raises(ValueError):
        await preview(apps, body)
    assert not apps.actions and client.updates == 0


@pytest.mark.asyncio
async def test_reject_unknown_fields_on_read():
    apps, client = build()
    with pytest.raises(ValueError):
        await apps.read("desk/get_record", {"record": "A77", "force": True})


@pytest.mark.asyncio
async def test_json_text_that_already_matches_cannot_be_replayed():
    apps, client = build()
    client.text_only = True
    client.state = ARGS.copy()
    with pytest.raises(ValueError):
        await preview(apps)
    assert not apps.actions and client.updates == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        None,
        {"content": [None]},
        {"content": "invalid"},
        {"content": [{"type": "text", "text": '{"id":1,"id":2}'}]},
    ],
)
async def test_malformed_application_states_do_not_queue_an_action(body):
    from taskbridge import MCPError

    apps, client = build()

    async def broken(*args):
        return body

    client.call_tool = broken
    with pytest.raises(MCPError):
        await preview(apps)
    assert not apps.actions


@pytest.mark.asyncio
async def test_plain_bracketed_text_is_data_only():
    apps, client = build()

    async def label(*args):
        return {"content": [{"type": "text", "text": "[Status] waiting"}]}

    client.call_tool = label
    returned = await apps.read(**READ)
    assert returned["text"] == ["[Status] waiting"] and returned["data"] is None

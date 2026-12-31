"""Exact application numbers through model streaming, MCP and independent read-back."""

import base64
import json
from decimal import Decimal

import pytest

import taskbridge
from axiom.apps import identity
from axiom.jsondata import application_data, application_json
from axiom.upstream import parse_arguments
from tests.simulator import Evaluator, Model, call, server
from tests.test_apps import App

BEFORE = "9007199254740993.0"
AFTER = "9007199254740993.1"


@pytest.mark.parametrize("v", [BEFORE, AFTER, "1e-400", "-4.56789012345678901", "1e30000"])
def test_numbers_and_number_like_strings_round_trip_with_their_types(v):
    irregular = 'sample "X"\nµL\\0 {"v": "05.5"}'
    value = Decimal(v)
    args = {"record": "AA", "limit": [{irregular: value, "quoted": v}], "enabled": False}
    body = application_json(args)
    assert json.loads(body, parse_float=Decimal) == args
    assert application_data(body) == args
    assert identity("request", args) == identity("request", dict(reversed(list(args.items()))))
    assert identity("value", v) != identity("value", value)
    for name in ("mcp_preview", "mcp_read"):
        event = {"name": name, "arguments": body}
        assert parse_arguments(event) == args
        assert json.loads(event["arguments"], parse_float=Decimal) == args
    # A transport change for MCP cannot enable lossy arguments elsewhere.
    event = {"name": "verify_claim", "arguments": body}
    assert isinstance(parse_arguments(event), str) and event["arguments"] == "{}"


@pytest.mark.parametrize("value", [Decimal("Infinity"), Decimal("NaN"), float("-inf")])
def test_non_finite_values_never_cross_the_app_boundary(value):
    with pytest.raises(ValueError):
        application_json({"quoted": "1e-999", "value": value})


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["distinct", "notification", "same", "conflict", "invalid bytes"])
async def test_rpc_requires_exactly_one_corresponding_reply(mode):
    class Service:
        async def http(self, *args, **kwargs):
            values = [{"id": 1, "result": {"id": "A"}}]
            if mode == "notification":
                values.append({"method": "notifications/progress", "params": {}})
            else:
                values.append(
                    {
                        "id": 2 if mode == "distinct" else 1,
                        "result": {"id": "B" if mode == "conflict" else "A"},
                    }
                )
            body = b"\xff" if mode == "invalid bytes" else json.dumps(values).encode()
            return {"status": 200, "headers": {}, "body": body}

    client = taskbridge.MCPClient(Service(), "http://example.invalid/mcp")
    if mode in ("distinct", "notification"):
        assert await client.rpc("tools/call") == {"id": "A"}
    else:
        with pytest.raises(taskbridge.MCPError):
            await client.rpc("tools/call")


def last_tool(req):
    text = next(m["content"] for m in reversed(req["messages"]) if m["role"] == "tool")
    return json.loads(text.rsplit("\nRemaining ", 1)[0], parse_float=Decimal)


class LimitDesk(App):
    def __init__(self, drift):
        super().__init__(delay=False)
        self.drift = drift
        self.reads = 0

    def answer(self, msg):
        payload = base64.b64decode(msg["body_b64"], validate=True)
        request = json.loads(payload, parse_float=Decimal)
        if request["method"] != "tools/call":
            return super().answer(msg)
        params = request["params"]
        if params["name"] == "update_record":
            self.changes.append(params["arguments"])
            return {"ok": False, "error": "application timeout after change"}
        assert params == {"name": "get_record", "arguments": {"record": "A77"}}
        self.reads += 1
        raw = AFTER if self.changes else BEFORE
        if self.reads == 2 and self.drift:
            raw = json.dumps(raw)
        record = '{"record":"A77","limit":' + raw + "}"
        answer = (
            '{"jsonrpc":"2.0","id":'
            + str(request["id"])
            + ',"result":{"structuredContent":'
            + record
            + "}}"
        )
        stream = ("event: message\r\ndata: " + answer + "\r\n\r\n").encode()
        return {
            "ok": True,
            "status": 200,
            "headers": {},
            "body_b64": base64.b64encode(stream).decode(),
            "truncated": False,
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", [False, True])
async def test_exact_preview_must_still_match_on_commit_and_after_timeout(drift):
    app = LimitDesk(drift)
    memo = {}
    proposed = (
        '{"tool":"desk/update_record","arguments":{"record":"A77","limit":'
        + AFTER
        + '},"readback":{"tool":"desk/get_record","arguments":{"record":"A77"}},"target":"A77"}'
    )

    def commit(req):
        preview = last_tool(req)
        assert preview["existing"]["data"]["limit"] == Decimal(BEFORE)
        assert preview["arguments"]["limit"] == Decimal(AFTER)
        memo["key"] = preview["preview_id"]
        return [call("mcp_commit", {"preview_id": memo["key"]}, "commit")]

    def retry(req):
        reply = last_tool(req)
        if drift:
            assert "state changed" in reply["detail"]
        else:
            assert reply["state"] == "target seen after change"
            assert reply["after"]["data"]["limit"] == Decimal(AFTER)
        return [call("mcp_commit", {"preview_id": memo["key"]}, "replay")]

    script = [[call("mcp_preview", proposed, "step1")], commit, retry, "Review completed."]
    if drift:
        script.append("The record changed before commit. No application write was made.")
    async with Model(script) as model, server(model, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        ev = Evaluator(
            {}, "Update the specified limit on record A77 in the desk application.", model, apps=app
        )
        result = await ev.run(url)
        assert len(model.seen) == (5 if drift else 4) and memo.get("key")
        if drift:
            assert "changed before commit" in model.seen[-1]["messages"][-1]["content"]
        # The second precondition read ends a drifted preview. A committed
        # record is reopened once immediately and once more at handoff.
        assert app.reads == (2 if drift else 4)
        assert ev.logs[-1]["action_rechecks"] == int(not drift)
        assert app.changes == ([] if drift else [{"record": "A77", "limit": Decimal(AFTER)}])
        assert ("target seen after change" in result) is not drift

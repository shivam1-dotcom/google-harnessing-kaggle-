"""Isolated, simulated MCP server. No real email, document or network action."""

import base64
import json

import pytest

import taskbridge
from axiom.apps import Applications
from tests.simulator import Evaluator, Model, call, server


class App:
    servers = [{"name": "desk", "url": "http://127.0.0.1:8050/mcp/", "transport": "streamable-http"}]

    def __init__(self, *, delay=True, timeout=True):
        self.methods = []
        self.changes = []
        self.delay = delay
        self.timeout = timeout
        self.state = {"record": "A77", "stage": "draft"}
        self.catalog_bytes = 0

    def answer(self, msg):
        assert msg["url"] == self.servers[0]["url"] and msg["method"] == "POST"
        req = json.loads(base64.b64decode(msg["body_b64"], validate=True))
        method = req["method"]
        self.methods.append(method)
        if method == "initialize":
            if self.delay:
                self.delay = False
                return {"status": 503, "body_b64": "", "ok": True}
            data = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "desk", "version": "1"},
            }
        else:
            assert msg["headers"]["Mcp-Session-Id"] == "simulated-session"
            assert msg["headers"]["MCP-Protocol-Version"] == "2025-06-18"
            if method == "notifications/initialized":
                return {"status": 202, "headers": {}, "body_b64": "", "ok": True}
            if method == "tools/list":
                if not req["params"]:
                    data = {
                        "tools": [
                            {
                                "name": f"get_sheet_{i}",
                                "description": "Catalog item " + "x" * 1000,
                                "inputSchema": {"type": "object", "properties": {}},
                            }
                            for i in range(550)
                        ],
                        "nextCursor": "p2",
                    }
                else:
                    assert req["params"] == {"cursor": "p2"}
                    data = {
                        "tools": [
                            {
                                "name": "get_record",
                                "description": "Read a record",
                                "inputSchema": {"type": "object"},
                                "annotations": {"readOnlyHint": True},
                            },
                            {
                                "name": "update_record",
                                "description": "Update a record",
                                "inputSchema": {"type": "object"},
                                "annotations": {"readOnlyHint": False},
                            },
                        ]
                    }
                self.catalog_bytes += len(json.dumps(data))
            elif method == "tools/call":
                params = req["params"]
                if params["name"] == "get_record":
                    assert params["arguments"] == {"record": "A77"}
                    data = {"structuredContent": self.state}
                else:
                    assert params["name"] == "update_record"
                    assert params["arguments"] == {"record": "A77", "stage": "closed"}
                    self.changes.append(params)
                    self.state = {"record": "A77", "stage": "closed"}
                    if self.timeout:
                        return {"ok": False, "error": "timed out after mutation"}
                    data = {"structuredContent": self.state}
            else:
                raise AssertionError("unknown method")
        packet = json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": data})
        if method in ("tools/call", "tools/list"):
            packet = "event: message\r\ndata: " + packet + "\r\n\r\n"
        return {
            "ok": True,
            "status": 200,
            "headers": {"Mcp-Session-Id": "simulated-session"},
            "body_b64": base64.b64encode(packet.encode()).decode(),
            "truncated": False,
        }


def extract(request):
    text = next(m["content"] for m in reversed(request["messages"]) if m["role"] == "tool")
    return json.loads(text.rsplit("\nRemaining", 1)[0])


@pytest.mark.asyncio
async def test_mcp_large_catalog_initialization_and_ambiguous_commit():
    app = App()
    record = {"tool": "desk/get_record", "arguments": {"record": "A77"}}
    change = {
        "tool": "desk/update_record",
        "arguments": {"record": "A77", "stage": "closed"},
        "target": "A77",
        "readback": record,
    }
    memo = {}

    def save_preview(req):
        preview = extract(req)
        assert preview["existing"]["data"]["stage"] == "draft"
        memo["id"] = preview["preview_id"]
        return [call("mcp_commit", {"preview_id": memo["id"]}, "authorized")]

    def duplicate(req):
        assert extract(req)["after"]["data"]["stage"] == "closed"
        return [call("mcp_commit", {"preview_id": memo["id"]}, "duplicate")]

    def finalize(req):
        assert "already attempted" in extract(req)["detail"]
        return "The updated record was re-read as closed."

    script = [
        [call("mcp_find", {"query": "record"}, "catalog")],
        [call("mcp_preview", change, "preview")],
        save_preview,
        duplicate,
        finalize,
    ]
    async with Model(script) as model, server(model) as url:
        ev = Evaluator({}, "Close the case A77 in the desk app and verify.", model, apps=app)
        msg = await ev.run(url)
        assert "target seen after change" in msg and "Unresolved" not in msg
        assert app.methods[:5] == [
            "initialize",
            "initialize",
            "notifications/initialized",
            "tools/list",
            "tools/list",
        ]
        assert app.catalog_bytes > 500_000 and len(app.changes) == 1
        # The final audit reopens the target without repeating the update.
        assert len(app.methods) == 10 and app.methods[5:] == ["tools/call"] * 5
        assert extract(model.seen[1])["count"] == 2
        assert max(len(json.dumps(r)) for r in model.seen) < 44000


@pytest.mark.asyncio
async def test_mcp_bad_route_and_truncation():
    assert not taskbridge.mcp_allows("https://others.invalid/", App.servers)
    for part in ["../child", "%2fetc", "%5C", "%2e%2e/end", "end;foo"]:
        assert not taskbridge.mcp_allows(App.servers[0]["url"] + part, App.servers)

    class Cut:
        async def http(self, *args, **kwargs):
            return {"truncated": True}

    client = taskbridge.MCPClient(Cut(), App.servers[0]["url"])
    with pytest.raises(taskbridge.MCPError):
        await client.initialize()

    async def repeated(*args, **kwargs):
        return {"tools": [], "nextCursor": "reused"}

    client.rpc = repeated
    with pytest.raises(taskbridge.MCPError):
        await client.list_tools()


@pytest.mark.asyncio
async def test_prevent_changed_state_or_wrong_destination():
    app = Applications(None)
    app.catalog = {
        "desk/get_record": {"name": "get_record"},
        "desk/update_record": {"name": "update_record"},
    }
    state = {"before": True}

    async def read(**kwargs):
        return state.copy()

    app.read = read
    back = {"tool": "desk/get_record", "arguments": {"record": "A"}}
    with pytest.raises(ValueError):
        await app.preview("desk/update_record", {"record": "B"}, back, "A")
    result = await app.preview("desk/update_record", {"record": "A"}, back, "A")
    state["before"] = False
    with pytest.raises(ValueError):
        await app.commit(result["preview_id"])
    assert app.summary()[0]["state"] == "changed before commit"


@pytest.mark.parametrize(
    ("name", "description", "properties", "hints", "expected"),
    [
        ("air_temperature", "Returns the observed temperature.", {}, {}, True),
        ("site_count", "Returns the number of sites.", {}, {"readOnlyHint": False}, False),
        ("site_count", "Returns the number of sites.", {"id": {"type": "string"}}, {}, False),
        ("lookupAndDelete", "Returns the item.", {}, {"readOnlyHint": True}, False),
        ("clearInbox", "Returns the total.", {}, {}, False),
        ("pending", "Returns the count and marks all as read.", {}, {}, False),
        ("snapshot", "Shows current state.", {}, {"destructiveHint": True}, False),
        ("unknown", "", {}, {}, False),
    ],
)
def test_noun_queries_and_mutation_markers(name, description, properties, hints, expected):
    app = Applications(None)
    app.catalog["service/" + name] = dict(
        name=name,
        description=description,
        annotations=hints,
        inputSchema={"type": "object", "properties": properties},
    )
    assert app.is_read("service/" + name) is expected


@pytest.mark.asyncio
async def test_no_wrong_target_or_extra_arguments():
    app = Applications(None)
    app.catalog = {
        "a/count": {"name": "count", "inputSchema": {"type": "object", "properties": {}}},
        "a/get": {"name": "get"},
        "a/update": {"name": "update"},
    }
    with pytest.raises(ValueError, match="unexpected arguments"):
        await app.read("a/count", {"id": 1})

    async def read(**kwargs):
        return {"id": "A"}

    app.read = read
    with pytest.raises(ValueError, match="intended target"):
        await app.preview("a/update", {"id": "B"}, {"tool": "a/get", "arguments": {"id": "A"}}, "B")
    assert not app.actions

"""Exercise stop, no-op and repair paths over the real bridge with a private fake service."""

from __future__ import annotations

import base64
import json

import pytest

from tests.simulator import Evaluator, Model, call, server

INSTRUCTION = "Read sensor_reference and save the returned value verbatim to tag.txt."


class Register:
    servers = [{"name": "station", "url": "http://127.0.0.1:8113/mcp/", "transport": "streamable-http"}]

    def __init__(self, observations):
        self.observations = iter(observations)
        self.reads = 0

    def answer(self, request):
        assert request["url"] == self.servers[0]["url"]
        data = json.loads(base64.b64decode(request["body_b64"]))
        method = data["method"]
        if method == "notifications/initialized":
            return {"status": 202, "body_b64": "", "headers": {}}
        if method == "initialize":
            packet = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "station", "version": "1"},
            }
        elif method == "tools/list":
            packet = {
                "tools": [
                    {
                        "name": "sensor_reference",
                        "description": "Read the active instrument reference.",
                        "inputSchema": {"type": "object", "properties": {}},
                        "annotations": {"readOnlyHint": True},
                    }
                ]
            }
        else:
            assert method == "tools/call"
            assert data["params"]["name"] == "sensor_reference"
            assert not data["params"]["arguments"]
            self.reads += 1
            packet = {"content": [{"type": "text", "text": next(self.observations)}]}
        raw = json.dumps({"jsonrpc": "2.0", "id": data["id"], "result": packet}).encode()
        return {
            "status": 200,
            "body_b64": base64.b64encode(raw).decode(),
            "headers": {"Content-Type": "application/json"},
        }


@pytest.mark.asyncio
async def test_repeat_reconciles_pending_work_without_more_model_or_app_traffic():
    app = Register(["R54-P8", "R54-P8"])
    script = [[call("sensor_reference", {}, address)] for address in ("query-a", "query-b")]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(
            {"/app/preserve.bin": b"unchanged"}, INSTRUCTION, model, apps=app, real_storage=True
        )
        await ev.run(url)
    assert len(model.seen) == app.reads == 2
    assert ev.memory.files["/app/tag.txt"] == b"R54-P8"
    assert ev.memory.files["/app/preserve.bin"] == b"unchanged"
    assert len(ev.memory.promoted) == 1
    assert ev.logs[-1]["exit_reviews"] == ev.logs[-1]["repairs"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["wrong-attempt", "previous-file", "correct", "ambiguous", "control"])
async def test_repair_uses_actual_return_and_never_replaces_existing_material(mode):
    app = Register(["PV-1006", "PV-1008"])
    files = {"/app/tag.txt": b"prior"} if mode == "previous-file" else {}
    script = [[call("mcp_read", {"tool": "station/sensor_reference", "arguments": {}}, "observe")]]
    if mode in {"wrong-attempt", "correct"}:
        value = "PV-1006\n" if mode == "correct" else "PV-1008"
        script.append([call("write_file", {"path": "tag.txt", "content": value}, "write")])
    if mode == "ambiguous":
        script.append([call("sensor_reference", {}, "observe-again")])
    script.extend(["finished", "could not verify"])
    async with Model(script) as model, server(model, "B" if mode == "control" else "E") as url:
        ev = Evaluator(files, INSTRUCTION, model, apps=app, real_storage=True)
        await ev.run(url)
    assert app.reads == (2 if mode == "ambiguous" else 1)
    if mode == "wrong-attempt":
        assert ev.memory.files["/app/tag.txt"] == b"PV-1006"
        assert ev.logs[-1]["repairs"] == 1
    elif mode == "correct":
        assert ev.memory.files["/app/tag.txt"] == b"PV-1006\n"
        assert ev.logs[-1]["repairs"] == 0
    elif mode == "previous-file":
        assert ev.memory.files["/app/tag.txt"] == b"prior"
        assert not ev.memory.promoted
    else:
        assert "/app/tag.txt" not in ev.memory.files
        assert not ev.memory.promoted

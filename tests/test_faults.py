"""Transport and storage faults exercise the production worker, not a local route."""

import asyncio
import base64
import json

import pytest
import websockets

import taskbridge
from axiom.io import checks_exec, safe_command
from axiom.repair import Regression
from tests.fixtures import beam
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_native import pdf_data


@pytest.mark.asyncio
async def test_wire_limits_and_reordering():
    async def solve(session):
        answers = await asyncio.gather(*(session.exec("echo " + str(i), 500) for i in range(12)))
        assert [a["output"] for a in answers] == list(map(str, range(12)))
        assert await session.write_file("out", b"0123456789") == 10
        return "complete"

    async with websockets.serve(
        lambda ws: taskbridge._session(ws, solve), "127.0.0.1", 0, ping_interval=None
    ) as sock:
        port = sock.sockets[0].getsockname()[1]
        url = f"ws://127.0.0.1:{port}"
        async with websockets.connect(url, proxy=None) as ws:
            await ws.send(
                json.dumps(
                    dict(
                        type="task",
                        protocol=1,
                        instruction="bounded",
                        limits={"max_write_bytes": 3, "exec_timeout_sec": 17},
                    )
                )
            )
            old = []
            for group in (8, 4):
                chunk = [json.loads(await ws.recv()) for _ in range(group)]
                assert all(m["timeout_sec"] == 17 for m in chunk)
                if group == 8:
                    with pytest.raises(TimeoutError):
                        await asyncio.wait_for(ws.recv(), 0.08)
                    await ws.send(
                        json.dumps(
                            {"type": "result", "id": 1, "ok": True, "output": "wrong numerical ID"}
                        )
                    )
                    with pytest.raises(TimeoutError):
                        await asyncio.wait_for(ws.recv(), 0.05)
                for item in reversed(chunk):
                    old.append(item["id"])
                    await ws.send(
                        json.dumps(
                            dict(
                                type="result",
                                id=item["id"],
                                output=item["command"].split()[1],
                                exit_code=0,
                            )
                        )
                    )
            assert len(set(old)) == 12
            data = b""
            for n in range(4):
                m = json.loads(await ws.recv())
                block = base64.b64decode(m["content_b64"])
                assert len(block) <= 3 and m["append"] == (n > 0)
                data += block
                await ws.send(json.dumps(dict(type="result", id=m["id"], ok=True, size=len(data))))
            assert data == b"0123456789"
            assert json.loads(await ws.recv()) == {"type": "done", "final_message": "complete"}
        for bad in (
            b'{"type":"task","instruction":"x","protocol":1}',
            json.dumps({"type": "task", "instruction": "bad", "protocol": 2}),
        ):
            async with websockets.connect(url, proxy=None) as ws:
                await ws.send(bad)
                assert json.loads(await ws.recv())["type"] == "error"


@pytest.mark.asyncio
async def test_http_failures_and_opaque_state():
    # Multiple sessions share a server process, and never share project memory.
    async with (
        Model([429, 503, "cut", [call("bash", {"command": "pwd"}, "unique")], "done"]) as model,
        server(model) as url,
    ):
        ev = Evaluator({}, "Locate the task workspace.", model)
        assert "done" in await ev.run(url)
        assert len(model.seen) == 5 and ev.logs[-1]["missing_usage_bound"] > 0
        assert sum(f["type"] == "exec" for f in ev.frames) == 1
        assert not any(f["type"] == "write_file" for f in ev.frames)
        assert sum(f["type"] == "usage" for f in ev.frames) == 2
        model.script = [400]
        ev = Evaluator({}, "Find available files.", model)
        before = len(model.seen)
        assert "ModelFault" in await ev.run(url)
        assert len(model.seen) == before + 1
        model.script = ["no_usage"]
        ev = Evaluator({}, "Reply briefly.", model)
        await ev.run(url)
        assert ev.logs[-1]["missing_usage_bound"] > 0 and ev.logs[-1]["observed_tokens"] == 0
        model.script = [
            [call("read_file", "{", "bad-json")],
            [call("bash", {"command": "pwd"}, "repeat")],
            [call("bash", {"command": "pwd"}, "repeat")],
            "end",
        ]
        ev = Evaluator({}, "Inspect with care.", model)
        await ev.run(url)
        assert sum(f["type"] == "exec" for f in ev.frames) == 1
        assert "duplicate call ID" in json.dumps(model.seen[-1])
        assert "valid JSON" in json.dumps(model.seen[-1]) and "unique" not in str(
            model.seen[-1]["messages"][1]
        )
        model.script = [
            [call("read_file", {"path": "first.txt"}, "A")],
            [call("read_file", {"path": "second.txt"}, "B")],
            "context",
            "finished",
        ]
        ev = Evaluator(
            {"/app/first.txt": b"T" * 7000, "/app/second.txt": b"material"},
            "Read first.txt and second.txt.",
            model,
        )
        await ev.run(url)
        assert len(json.dumps(model.seen[-1])) < len(json.dumps(model.seen[-2]))
        assert "Read first.txt" in json.dumps(model.seen[-1]) and "T" * 3000 not in json.dumps(
            model.seen[-1]
        )


@pytest.mark.asyncio
async def test_no_gateway_redirect_and_no_replay_after_invalid_request():
    async with Model(["redirect", "not reachable"]) as model, server(model, "E") as url:
        task = Evaluator({}, "Give a brief answer.", model)
        assert "ModelFault" in await task.run(url)
        assert len(model.seen) == 1 and len(model.script) == 1
        assert task.logs[-1]["missing_usage_bound"] > 0
        assert task.logs[-1]["model_errors"] == ["model status 307"]
        model.script = ["broken-response", "recovered"]
        task = Evaluator({}, "Try again after interrupted transport.", model)
        assert await task.run(url) == "recovered"
        usage = task.logs[-1]
        assert usage["calls"] == 2 and usage["model_errors"] == ["transient"]
        assert usage["provisional_worker_usd"] is None and usage["policy"] == "E"
        assert (
            usage["input_inclusive"] == 110
            and usage["cache_subset"] == 40
            and usage["output_tokens"] == 15
        )
        assert usage["observed_effort"] is None and usage["requested_effort"] == "xhigh"


@pytest.mark.parametrize(
    ("tool", "raw"),
    [
        ("read_file", '{"path":"file.csv","path":"other.csv"}'),
        ("read_file", '{"path":["file.csv"]}'),
        ("read_file", '{"path":"file.csv","page":true}'),
        ("verify_file", '{"path":"a.xlsx","ids":[1,2]}'),
        ("verify_file", '{"path":"a.xlsx","formulas":{"A1":{"value":1e309}}}'),
        ("verify_file", '{"path":"a.xlsx","formulas":{"A1":{"value":NaN}}}'),
        ("view_page", '{"path":"a.pdf","page":1,"box":[0,1,"2",3]}'),
        ("bash", '{"command":"pwd","timeout_sec":false}'),
        ("write_file", '{"path":"r.md","content":"\ud800"}'),
        ("linked_outputs", '{"inputs":[{"key":"x"}],"outputs":[],"calculations":[]}'),
    ],
)
def test_invalid_fields_never_reach_tools(tool, raw):
    from axiom.tools import TOOLS
    from harness import arguments

    with pytest.raises(ValueError):
        arguments({"name": tool, "arguments": raw}, TOOLS)


@pytest.mark.asyncio
async def test_pdf_sent_as_real_multimodal_payload():
    async with (
        Model(
            [
                [
                    call(
                        "view_page",
                        {"path": "drawing.pdf", "page": 1, "box": [0, 0, 0.8, 0.3]},
                        "vision",
                    )
                ],
                "Reviewed.",
            ]
        ) as model,
        server(model) as url,
    ):
        ev = Evaluator({"/app/drawing.pdf": pdf_data()}, "Read drawing.pdf.", model)
        await ev.run(url)
        payload = model.seen[1]["messages"][-1]["content"]
        assert payload[1]["type"] == "image_url"
        url = payload[1]["image_url"]["url"]
        assert url.startswith("data:image/png;base64,")
        assert base64.b64decode(url.split(",")[1]).startswith(b"\x89PNG")


@pytest.mark.asyncio
async def test_noop_and_stale_transactions():
    p, mem = project({"/app/r.md": b"valid"}, "Write r.md.")
    previous = {"/app/r.md": b"valid"}
    assert await p.tx.replace(previous, previous, bool) == previous
    assert not mem.promoted
    mem.files["/app/r.md"] = b"external change"
    with pytest.raises(Regression):
        await p.tx.replace(previous, previous, bool)
    with pytest.raises(Regression):
        await p.tx.replace({"/app/r.md": b"new"}, previous, bool)
    assert mem.files["/app/r.md"] == b"external change"
    with pytest.raises(Regression):
        await p.tx.replace(previous, previous, lambda _: False)


@pytest.mark.asyncio
async def test_broken_reads_and_writes():
    obj, mem = project({}, "Write memo.txt.")

    async def short(path, raw):
        return len(raw) - 1

    mem.write_file = short
    with pytest.raises(taskbridge.TaskError):
        await obj.io.stage(obj.io.scratch + "/document", b"x")
    for sample in [
        {"ok": True, "size": 2, "content_b64": "@!"},
        {"ok": True, "truncated": True},
        {"ok": True, "size": 3, "content_b64": "YQ=="},
        {"ok": False, "error": "disk"},
    ]:

        async def reply(_path, current=sample):
            return current

        mem.read_result = reply
        with pytest.raises(taskbridge.TaskError):
            await obj.io.read("memo.txt", missing=True)
    assert obj.io.truncations == 1


@pytest.mark.asyncio
async def test_early_budget_exit_keeps_protected_files():
    files, text, plan = beam()
    obj, mem = project(files, text)
    obj.plan(**plan)
    await obj.first_save()
    before = dict(obj.saved)
    obj.budget.started -= 58
    await obj.audit()
    assert obj.repairs == 0 and all(mem.files[k] == raw for k, raw in before.items())
    assert any(c.key == "source/L" and c.state == "FAIL" for c in obj.checks)


@pytest.mark.parametrize(
    "command",
    [
        "curl https://example.invalid/",
        "printenv",
        "echo $MODEL_API_KEY",
        "cat /proc/self/environ",
        "cat ../private",
        "cat /etc/shadow",
        "pip install something",
        "wget host",
        "read /verifier/output",
        "python -c 'import socket'",
    ],
)
def test_command_restrictions(command):
    with pytest.raises(ValueError):
        safe_command(command)


def test_protocol_success_is_not_exit_success():
    valid = {"ok": True, "exit_code": 0, "output": "fine"}
    assert checks_exec(valid) == "fine"
    for mutation in ({"timed_out": True}, {"exit_code": 1}, {"ok": False}, {"truncated": True}):
        with pytest.raises((taskbridge.TaskError, TimeoutError)):
            checks_exec({**valid, **mutation})
    with pytest.raises(taskbridge.TaskError):
        taskbridge._frame({"type": "log", "text": "x" * ((16 << 20) + 1)})
    with pytest.raises(taskbridge.TaskError):
        taskbridge._text("field", "\udfff")

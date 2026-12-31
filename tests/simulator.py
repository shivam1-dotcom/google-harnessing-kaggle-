"""Private loopback HTTP model and v1 evaluator. No selection path from the harness."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import secrets
import shlex
import socket
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath

import websockets

from axiom.io import PROMOTE
from tests.memory import Memory

HERE = Path(__file__).resolve().parents[1]


def call(name, args, ident):
    return {"name": name, "args": args, "id": ident}


class CutOff(list):
    """Tool deltas may look complete even though generation stopped at the output limit."""


class Model:
    def __init__(self, script):
        self.script = list(script)
        self.seen = []
        self.errors = []
        self.key = secrets.token_hex(24)
        self.arrived = asyncio.Event()
        self.closed = asyncio.Event()
        self.connections = set()
        self.deployment = "test-deployment"

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.http, "127.0.0.1", 0, limit=65536)
        self.url = "http://127.0.0.1:" + str(self.server.sockets[0].getsockname()[1]) + "/gateway/v1"
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()
        for writer in list(self.connections):
            writer.close()
        if not any(exc) and self.errors:
            raise self.errors[0]

    async def http(self, reader, writer):
        self.connections.add(writer)
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            lines = head.decode("ascii").split("\r\n")
            headers = {
                key.lower(): val.strip()
                for key, val in (line.split(":", 1) for line in lines[1:] if line)
            }
            if headers.get("authorization") != "Bearer " + self.key:
                writer.write(
                    b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
                return
            assert lines[0].startswith("POST /gateway/v1/chat/completions ")
            n = int(headers["content-length"])
            assert 0 < n < 8_000_000
            request = json.loads(await reader.readexactly(n))
            self.seen.append(request)
            self.arrived.set()
            assert request.get("stream") is True
            assert request["model"] == self.deployment
            if not self.script:
                raise AssertionError("unexpected model call")
            step = self.script.pop(0)
            if callable(step):
                step = step(request)
            if step == "redirect":
                writer.write(
                    b"HTTP/1.1 307 Temporary Redirect\r\nLocation: /gateway/v1/chat/completions\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
                await writer.drain()
                return
            if step == "broken-response":
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: 500\r\nConnection: close\r\n\r\ndata: {}\n\n"
                )
                await writer.drain()
                return
            if isinstance(step, int) or step == "context":
                code = 400 if step == "context" else step
                body = json.dumps(
                    {
                        "error": {
                            "message": "context length exceeded" if step == "context" else "test fault",
                            "type": "request",
                        }
                    }
                ).encode()
                writer.write(
                    f"HTTP/1.1 {code} Fault\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                    + body
                )
                await writer.drain()
                return
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\nCache-Control: no-cache\r\n\r\n"
            )
            await writer.drain()
            if step == "stall":
                await reader.read()
                self.closed.set()
                return

            def chunk(delta, finish=None, usage=None):
                row = {
                    "id": "chatcmpl-test",
                    "created": 1,
                    "object": "chat.completion.chunk",
                    "model": self.deployment,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]
                    if not usage
                    else [],
                }
                if usage:
                    row["usage"] = usage
                writer.write(b"data: " + json.dumps(row).encode() + b"\n\n")

            chunk({"role": "assistant", "reasoning_content": "PRIVATE_THOUGHT_TEST"})
            if step == "cut":
                chunk(
                    {
                        "tool_calls": [
                            {
                                "id": "incomplete",
                                "index": 0,
                                "type": "function",
                                "function": {"name": "write_file", "arguments": "{"},
                            }
                        ]
                    }
                )
                await writer.drain()
                return
            if isinstance(step, list):
                payloads = []
                for i, action in enumerate(step):
                    arguments = action["args"]
                    data = arguments if isinstance(arguments, str) else json.dumps(arguments)
                    pivot = max(1, len(data) // 2)
                    payloads.append((i, action, data, pivot))
                    chunk(
                        {
                            "tool_calls": [
                                {
                                    "index": i,
                                    "id": action["id"],
                                    "type": "function",
                                    "function": {"name": action["name"], "arguments": data[:pivot]},
                                    "extra_content": {
                                        "google": {"thought_signature": "opaque-" + action["id"]}
                                    },
                                }
                            ]
                        }
                    )
                for i, _, data, pivot in reversed(payloads):
                    chunk({"tool_calls": [{"index": i, "function": {"arguments": data[pivot:]}}]})
                chunk({}, "length" if isinstance(step, CutOff) else "tool_calls")
            else:
                chunk({"content": str(step)})
                chunk({}, "stop")
            if step != "no_usage":
                chunk(
                    {},
                    usage={
                        "prompt_tokens": 110,
                        "completion_tokens": 15,
                        "total_tokens": 125,
                        "prompt_tokens_details": {"cached_tokens": 40},
                    },
                )
            writer.write(b"data: [DONE]\n\n")
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception as exc:
            self.errors.append(exc)
        finally:
            self.connections.discard(writer)
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()


def environment(model, port, policy="D"):
    inherited = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "PATH",
            "TEMP",
            "TMP",
            "TMPDIR",
            "LANG",
            "LC_ALL",
            "COMSPEC",
            "PATHEXT",
        }
    }
    return {
        **inherited,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "MODEL_NAME": model.deployment,
        "MODEL_BASE_URL": model.url,
        "MODEL_API_KEY": model.key,
        "PORT": str(port),
        "AXIOM_POLICY": policy,
        "AXIOM_BIND_LOCAL": "1",
        "REASONING_EFFORT": "xhigh",
        "AXIOM_TOKEN_CAP": "200000",
        "MAX_OUTPUT_TOKENS": "4096",
        "NO_PROXY": "localhost,127.0.0.1",
    }


@contextlib.asynccontextmanager
async def server(model, policy="D", root=HERE, injected=None, *, interpreter=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    start = time.monotonic()
    env = environment(model, port, policy)
    if injected:
        env.update(injected)
        if (
            env["MODEL_BASE_URL"] != model.url
            or env["MODEL_API_KEY"] != model.key
            or env["MODEL_NAME"] != model.deployment
            or env["AXIOM_BIND_LOCAL"] != "1"
        ):
            raise ValueError("test endpoint and credentials must belong to the local simulator")
    proc = await asyncio.create_subprocess_exec(
        str(interpreter or sys.executable),
        "serve.py",
        cwd=root,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        line = await asyncio.wait_for(proc.stdout.readline(), 60)
        if b"listening on" not in line:
            failure = (
                (await proc.stderr.read()).decode(errors="replace").replace(model.key, "[redacted]")
            )
            raise AssertionError(f"startup failed: {failure[-1000:]}")
        model.startup = time.monotonic() - start
        yield f"ws://127.0.0.1:{port}"
    finally:
        if proc.returncode is None:
            proc.terminate()
        stdout, stderr = await asyncio.wait_for(proc.communicate(), 10)
        assert model.key.encode() not in stdout + stderr
        assert b"PRIVATE_THOUGHT_TEST" not in stdout + stderr


class Evaluator:
    def __init__(
        self, files, instruction, model, *, real_storage=False, apps=None, limit=60, write_cap=10000000
    ):
        self.memory = Memory(files)
        self.instruction = instruction
        self.model = model
        self.frames = []
        self.real_storage = real_storage
        self.apps = apps
        self.limit = limit
        self.write_cap = write_cap
        self.cancel_latency = None
        self.completed = []
        self.ids = set()
        self.mutations = {}
        self.logs = []
        self.reference = None

    async def promote(self, command):
        # Never execute submitted commands on the host. Translate only this
        # fixed transaction payload into a temp tree, then run trusted helper.
        args = shlex.split(command)
        assert len(args) == 5 and args[:4] == ["python3", "-I", "-c", PROMOTE]
        p = json.loads(args[-1])
        if not self.real_storage:
            return await self.memory.exec(command)

        def local(q):
            assert q.startswith(("/app/", "/tmp/")) and ".." not in PurePosixPath(q).parts
            path = self.root.joinpath(*PurePosixPath(q).parts[1:]).resolve()
            assert path.is_relative_to(self.root)
            return path

        translated = json.loads(json.dumps(p))
        translated["root"] = str(local(p["root"]))
        translated["dependencies"] = {str(local(k)): v for k, v in p.get("dependencies", {}).items()}
        for orig, r in zip(p["files"], translated["files"], strict=True):
            for field in ("path", "new", "old"):
                if orig[field]:
                    r[field] = str(local(orig[field]))
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-c",
            PROMOTE,
            json.dumps(translated),
            cwd=self.root,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={
                k: v
                for k, v in os.environ.items()
                if k.upper() in {"SYSTEMROOT", "PATH", "TEMP", "TMP", "WINDIR"}
            },
        )
        out, err = await asyncio.wait_for(proc.communicate(), 10)
        self.memory.step += 1
        for record in p["files"]:
            k = record["path"]
            if local(k).is_file():
                raw = local(k).read_bytes()
                self.memory.files[k] = raw
                self.memory.promoted.append((self.memory.step, k, raw))
            else:
                self.memory.files.pop(k, None)
        return {
            "exit_code": proc.returncode,
            "output": (out + err).decode(),
            "timed_out": False,
            "truncated": False,
        }

    def backing_file(self, path):
        local = self.root.joinpath(*PurePosixPath(path).parts[1:]).resolve()
        assert local.is_relative_to(self.root)
        return local

    async def answer(self, msg):
        kind = msg["type"]
        if kind == "read_file":
            path = msg["path"]
            if self.real_storage:
                local = self.backing_file(path)
                # A mirror is for test assertions only. Never return the last
                # observation after a deletion, move, or failed disk read.
                self.memory.files.pop(path, None)
                try:
                    self.memory.files[path] = local.read_bytes()
                except FileNotFoundError:
                    pass
                except OSError:
                    return {"ok": False, "error": "path is not a readable file"}
            return await self.memory.read_result(path)
        if kind == "write_file":
            raw = base64.b64decode(msg["content_b64"], validate=True)
            assert len(raw) <= self.write_cap
            path = msg["path"]
            append = msg.get("append", False)
            if self.real_storage:
                local = self.backing_file(path)
                self.memory.files.pop(path, None)
                self.memory.requests.append(("write", path))
                try:
                    local.parent.mkdir(parents=True, exist_ok=True)
                    with local.open("ab" if append else "wb") as stream:
                        stream.write(raw)
                    self.memory.files[path] = local.read_bytes()
                    n = len(self.memory.files[path])
                except OSError:
                    return {"ok": False, "error": "path is not a writable file"}
            else:
                n = await self.memory.write_file(path, raw, append)
            return {"size": n, "ok": True}
        if kind == "http":
            assert self.apps is not None
            return self.apps.answer(msg)
        if kind == "exec":
            assert 1 <= msg["timeout_sec"] <= 60
            if msg["command"] == "pwd":
                return {"exit_code": 0, "output": "/app\n", "timed_out": False, "truncated": False}
            return await self.promote(msg["command"])
        raise AssertionError(f"Unexpected frame {kind}")

    async def run(self, url, *, cancel=False):
        start = time.monotonic()
        async with asyncio.timeout(65):
            with tempfile.TemporaryDirectory(prefix="axiom-test-") as d:
                self.root = await asyncio.to_thread(Path(d).resolve)
                for k, v in self.memory.files.items():
                    loc = self.root.joinpath(*PurePosixPath(k).parts[1:]).resolve()
                    assert loc.is_relative_to(self.root)
                    loc.parent.mkdir(parents=True, exist_ok=True)
                    loc.write_bytes(v)
                async with websockets.connect(
                    url, proxy=None, max_size=16 << 20, ping_interval=None
                ) as ws:
                    await ws.send(
                        json.dumps(
                            {
                                "type": "task",
                                "protocol": 1,
                                "session": secrets.token_hex(8),
                                "instruction": self.instruction,
                                "workdir": "/app",
                                "limits": {
                                    "agent_timeout_sec": self.limit,
                                    "exec_timeout_sec": 60,
                                    "max_output_bytes": 100000,
                                    "max_write_bytes": self.write_cap,
                                },
                                "mcp_servers": self.apps.servers if self.apps else [],
                            }
                        )
                    )
                    if cancel:
                        await asyncio.wait_for(self.model.arrived.wait(), 15)
                        cancel_at = time.monotonic()
                        await ws.send(json.dumps({"type": "cancel", "reason": "timeout"}))
                    async for frame in ws:
                        assert isinstance(frame, str) and len(frame.encode()) <= 16 << 20
                        assert self.model.key not in frame and "PRIVATE_THOUGHT_TEST" not in frame
                        msg = json.loads(frame)
                        if self.reference is not None:
                            reference = self.reference
                            assert msg == reference.parse_frame(frame)
                            if msg["type"] in reference.REQUESTS:
                                reference.check_request(msg)
                            elif msg["type"] == "usage":
                                reference.check_usage(msg)
                        self.frames.append(msg)
                        if msg["type"] in ("done", "error"):
                            if cancel:
                                self.cancel_latency = time.monotonic() - cancel_at
                            self.completed.append(msg)
                        elif msg["type"] == "log":
                            if msg["text"].startswith("{"):
                                self.logs.append(json.loads(msg["text"]))
                        elif msg["type"] != "usage":
                            key = msg["id"]
                            assert isinstance(key, str) and 0 < len(key) <= 128 and key not in self.ids
                            self.ids.add(key)
                            result = await self.answer(msg)
                            await ws.send(
                                json.dumps({"type": "result", "id": key, "ok": True, **result})
                            )
        self.wall = time.monotonic() - start
        assert len(self.completed) == 1 and self.completed[0]["type"] == "done", self.completed
        return self.completed[0]["final_message"]

"""MCP through the evaluator's advertised servers only, with at-most-once mutations."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass

import taskbridge

from .evidence import stable

READ = re.compile(
    r"^(?:get|list|search|find|read|fetch|inspect|describe|view|query|lookup|show|count|preview)(?:[_A-Z-]|$)"
)
MUTATE = re.compile(
    r"(?:^|[\W_])(?:send|post|create|delete|put|remove|add|edit|update|patch|move|replace|publish|save|set|reply|close|write|commit|upload|append|mark|approve|reset|clear|run|execute|change|archive|invite|forward|cancel|apply|submit|revoke|grant|trash|register|alter|insert|open|transfer|buy|purchase|pay|start|stop|schedule|refresh|notify|copy|merge|sign|accept|toggle|modify|trigger)(?:s|es)?(?:[\W_]|$)",
    re.I,
)
RETRIEVAL = re.compile(r"^(?:returns?|retrieves?|lists?|fetches|shows?|reads?)\s", re.I)


@dataclass
class Pending:
    server: str
    name: str
    args: dict
    readback: dict
    before: str
    target: str
    state: str = "preview"


def contains_value(obj, value: str) -> bool:
    """Match a field value exactly, never a key or a partial ID."""
    if isinstance(obj, dict):
        return any(contains_value(v, value) for v in obj.values())
    if isinstance(obj, list):
        return any(contains_value(v, value) for v in obj)
    return isinstance(obj, (str, int)) and str(obj) == value


def matches_record(obj, args: dict) -> bool:
    if isinstance(obj, list):
        return any(matches_record(v, args) for v in obj)
    if isinstance(obj, dict):
        return (bool(args) and all(k in obj and obj[k] == v for k, v in args.items())) or any(
            matches_record(v, args) for v in obj.values()
        )
    return False


class Applications:
    def __init__(self, session):
        self.session = session
        self.catalog = {}
        self.clients = {}
        self.failures = []
        self.actions: dict[str, Pending] = {}
        self.reads: set[str] = set()

    async def start(self):
        async def setup(spec):
            server = spec.get("name")
            if not server or not spec.get("url"):
                return
            client = taskbridge.MCPClient(
                self.session, spec["url"], client="axiomforge", timeout_sec=60
            )
            for i in range(3):
                try:
                    await client.initialize()
                    tools = await client.list_tools()
                    additions = {}
                    for tool in tools:
                        key = server + "/" + tool["name"]
                        if key in self.catalog or key in additions:
                            raise taskbridge.MCPError("duplicate tool name")
                        additions[key] = tool
                    self.clients[server] = client
                    self.catalog.update(additions)
                    return
                except (taskbridge.MCPError, taskbridge.TaskError, TimeoutError, ValueError):
                    if i == 2:
                        self.failures.append(server)
                    else:
                        client = taskbridge.MCPClient(self.session, spec["url"], client="axiomforge")
                        await asyncio.sleep(0.15 * (2**i))

        await asyncio.gather(*(setup(spec) for spec in self.session.mcp_servers))

    def find(self, query: str, offset: int = 0) -> dict:
        if type(offset) is not int or offset < 0:
            raise ValueError("invalid offset")
        words = set(re.findall("[a-z0-9]+", query.lower()))
        ranked = []
        for k, t in self.catalog.items():
            score = sum(
                3 if w in k.lower() else 1 if w in t["description"].lower() else 0 for w in words
            )
            if not words or score:
                ranked.append((-score, k))
        keys = [k for _, k in sorted(ranked)]
        shown = []
        size = 0
        for key in keys[offset : offset + 12]:
            tool = self.catalog[key]
            row = {
                "tool": key,
                "description": tool["description"][:600],
                "schema": tool["inputSchema"],
                "read_only": self.is_read(key),
            }
            used = len(json.dumps(row))
            if size + used > 12000 and shown:
                break
            shown.append(row)
            size += used
        n = offset + len(shown)
        return {"tools": shown, "next_offset": n if n < len(keys) else None, "count": len(keys)}

    def is_read(self, key: str) -> bool:
        spec = self.catalog[key]
        name = spec["name"]
        hints = spec.get("annotations") or {}
        words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
        if not isinstance(hints, dict) or hints.get("destructiveHint") or MUTATE.search(words):
            return False
        if "readOnlyHint" in hints:
            return hints["readOnlyHint"] is True
        if READ.match(name):
            return True
        # Some advertised scalar queries have a noun name, no annotations and
        # an explicitly empty object schema. Do not extend this to arbitrary tools.
        schema = spec.get("inputSchema", {})
        description = spec.get("description", "").strip()
        return bool(
            schema.get("type") == "object"
            and schema.get("properties") == {}
            and not schema.get("required")
            and RETRIEVAL.match(description)
            and not MUTATE.search(description)
        )

    async def _raw(self, key: str, arguments: dict) -> dict:
        if key not in self.catalog or not isinstance(arguments, dict):
            raise ValueError("unknown tool or arguments")
        server, _, name = key.partition("/")
        response = await self.clients[server].call_tool(name, arguments)
        if response.get("isError"):
            raise taskbridge.MCPError("application rejected request")
        data = response.get("structuredContent")
        content = [
            item.get("text", "") for item in response.get("content", []) if item.get("type") == "text"
        ]
        if data is None and not content:
            raise taskbridge.MCPError("missing state")
        return {"data": data, "text": content}

    async def read(self, tool: str, arguments: dict) -> dict:
        if tool not in self.catalog or not self.is_read(tool):
            raise ValueError("select a read tool, mutations require preview")
        schema = self.catalog[tool].get("inputSchema", {})
        if schema.get("properties") == {} and arguments and not schema.get("additionalProperties"):
            raise ValueError("unexpected arguments for advertised empty schema")
        data = await self._raw(tool, arguments)
        self.reads.add(tool)
        return data

    async def preview(self, tool: str, arguments: dict, readback: dict, target: str) -> dict:
        if tool not in self.catalog or self.is_read(tool) or not target.strip():
            raise ValueError("mutation and specific target required")
        server, _, name = tool.partition("/")
        if readback.get("tool", "").partition("/")[0] != server:
            raise ValueError("read-back must use the same server")
        if not isinstance(arguments, dict) or not contains_value(arguments, target):
            raise ValueError("target must appear in the action arguments")
        if any(
            p.server == server and p.name == name and p.target == target and p.state == "uncertain"
            for p in self.actions.values()
        ):
            raise ValueError("ambiguous earlier write. Reconcile by reading, do not retry")
        token = stable("action", tool, arguments)
        if token in self.actions and self.actions[token].state != "preview":
            raise ValueError("already attempted. Reconcile by reading")
        before = await self.read(**readback)
        if not contains_value(readback.get("arguments"), target) and not contains_value(before, target):
            raise ValueError("read-back does not address the intended target")
        if len(arguments) > 1 and matches_record(before, arguments):
            raise ValueError("requested record already present. Do not replay")
        self.actions[token] = Pending(
            server, name, arguments, readback, stable("state", before), target
        )
        return {
            "preview_id": token,
            "existing": before,
            "tool": tool,
            "arguments": arguments,
            "instruction": "Check exact destination and existing state before committing once.",
        }

    async def commit(self, preview_id: str) -> dict:
        item = self.actions.get(preview_id)
        if not item or item.state != "preview":
            raise ValueError("unknown or already attempted preview")
        current = await self.read(**item.readback)
        if stable("state", current) != item.before:
            item.state = "changed before commit"
            raise ValueError("state changed. Reconcile first")
        item.state = "uncertain"
        try:
            await self._raw(item.server + "/" + item.name, item.args)
        except (taskbridge.TaskError, taskbridge.MCPError, TimeoutError):
            pass
        try:
            after = await self.read(**item.readback)
        except (taskbridge.TaskError, taskbridge.MCPError, TimeoutError):
            return {"state": item.state, "advice": "Read separately, do not replay"}
        if (
            stable("state", after) != item.before
            and contains_value(after, item.target)
            and len(item.args) > 1
            and matches_record(after, item.args)
        ):
            item.state = "target seen after change"
        return {
            "state": item.state,
            "after": after,
            "advice": "Check requested details. Never repeat a write.",
        }

    def summary(self) -> list[dict]:
        return [
            {"tool": v.server + "/" + v.name, "state": v.state, "target": v.target}
            for v in self.actions.values()
        ]

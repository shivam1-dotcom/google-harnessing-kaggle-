"""MCP through the evaluator's advertised servers only, with at-most-once mutations."""

from __future__ import annotations

import asyncio
import copy
import json
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

import taskbridge

from .checks import Check, State, result
from .evidence import Deliverable, Graph, Source, stable
from .io import TaskIO
from .jsondata import application_data, application_json, same

READ = re.compile(
    r"^(?:get|list|search|find|read|fetch|inspect|describe|view|query|lookup|show|count|preview)(?:[_A-Z-]|$)"
)
MUTATE = re.compile(
    r"(?:^|[\W_])(?:send|post|create|delete|put|remove|add|edit|update|patch|move|replace|publish|save|set|reply|close|write|commit|upload|append|mark|approve|reset|clear|run|execute|change|archive|invite|forward|cancel|apply|submit|revoke|grant|trash|register|alter|insert|open|transfer|buy|purchase|pay|start|stop|schedule|refresh|notify|copy|merge|sign|accept|toggle|modify|trigger)(?:s|es)?(?:[\W_]|$)",
    re.I,
)
RETRIEVAL = re.compile(r"^(?:returns?|retrieves?|lists?|fetches|shows?|reads?)\s", re.I)
PROHIBITED = re.compile(
    r"\b(?:never|do not|don['’]t|must not|shall not|avoid|without)\s+"
    r"(?:call(?:ing)?|invok(?:e|ing)|us(?:e|ing)|query(?:ing)?|read(?:ing)?|access(?:ing)?)\s+"
    r"(?:(?:the|an?|named|tool|application|MCP|function|endpoint)\s+){0,5}"
    r"[\x60'\"]?([\w-]+(?:/[\w-]+)?)(?![\w/-])",
    re.I,
)


def forbidden_tools(text: str) -> set[str]:
    """Honor explicit named prohibitions on every application call path."""
    return {m[1].casefold() for m in PROHIBITED.finditer(text)}


def read_limits(text: str) -> dict[str, int]:
    """Recognize explicit ceilings on a named query, without interpreting minimums."""
    limits = {}
    for match in re.finditer(
        r"\b(?:call|invoke|query|use|read)\s+(?:the\s+)?(?:tool\s+)?"
        r"[\x60'\"]?([\w-]+(?:/[\w-]+)?)[\x60'\"]?\s+"
        r"(?:(?:at most|no more than|only|exactly|up to)\s+)?"
        r"(once|twice|(?:\d{1,6}|one|two|three|four)\s+times?)\b",
        text,
        re.I,
    ):
        key, count = match[1].casefold(), match[2].casefold().split()[0]
        number = {"once": 1, "twice": 2, "one": 1, "two": 2, "three": 3, "four": 4}
        n = number[count] if count in number else int(count)
        limits[key] = min(n, limits.get(key, n))
    return limits


def object_read(words: str, description: str, spec: dict) -> bool:
    """Distinguish a noun at the end of a read name from an additional operation.

    A hint alone is insufficient. Require an argument-free operation, an
    explicit read predicate and a matching noun in the entire description.
    """
    hints = spec.get("annotations")
    if (
        not isinstance(hints, dict)
        or hints.get("readOnlyHint") is not True
        or hints.get("destructiveHint")
    ):
        return False
    shape = spec.get("inputSchema")
    if (
        not isinstance(shape, dict)
        or shape.get("type") != "object"
        or shape.get("properties") != {}
        or shape.get("required", []) != []
        or shape.get("additionalProperties", False) is not False
    ):
        return False
    parts = re.split(r"[_-]", words.casefold())
    if (
        not 2 <= len(parts) <= 6
        or parts[0] not in {"read", "get", "fetch", "poll", "inspect", "lookup", "query", "view"}
        or parts[-1] not in {"mark", "register", "schedule", "archive"}
    ):
        return False
    subject = re.fullmatch(
        r"(?:reads?|returns?|retrieves?|shows?|fetches)\s+((?:[a-z0-9]+\s+){0,6})"
        + re.escape(parts[-1])
        + r"\.?",
        description.strip(),
        re.I,
    )
    if not subject:
        return False
    context = " ".join(parts[1:-1] + [subject[1]])
    return not MUTATE.search(context) and not re.search(
        r"\b(?:and|or|to|then|with|for|will|after|before|by|also|if|without|not)\b", context, re.I
    )


@dataclass
class Pending:
    server: str
    name: str
    args: dict
    readback: dict
    before: str
    target: str
    state: str = "preview"

    @property
    def query(self) -> str:
        return identity("query", self.readback)


def contains_value(obj, value: str) -> bool:
    """Match a field value exactly, never a key or a partial ID."""
    if isinstance(obj, dict):
        return any(contains_value(v, value) for v in obj.values())
    if isinstance(obj, list):
        return any(contains_value(v, value) for v in obj)
    return type(obj) in (str, int) and str(obj) == value


def identity(kind, *parts):
    # A quoted identifier and a decimal number with the same characters are
    # different application states. Keep type in the precondition snapshot.
    return stable(kind, application_json(parts, sort_keys=True))


def compatible(value, schema, depth=0):
    """Check the advertised shape before sending. Servers enforce their full schema."""
    if depth > 20 or not isinstance(schema, dict):
        raise ValueError("unsupported application schema")
    kind = schema.get("type")
    types = {
        "object": (dict,),
        "array": (list,),
        "number": (float, int, Decimal),
        "integer": (int,),
        "null": (type(None),),
        "boolean": (bool,),
        "string": (str,),
    }
    allowed = kind if isinstance(kind, list) else [kind]
    if kind and not any(k in types and type(value) in types[k] for k in allowed):
        raise ValueError("application argument type mismatch")
    if "enum" in schema and not any(same(value, option, numeric=True) for option in schema["enum"]):
        raise ValueError("unadvertised application option")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        required = schema.get("required", [])
        if (
            not isinstance(props, dict)
            or not isinstance(required, list)
            or set(required) - value.keys()
        ):
            raise ValueError("missing application arguments")
        extra = schema.get("additionalProperties")
        if (
            extra is False or (schema.get("properties") == {} and extra is None)
        ) and value.keys() - props.keys():
            raise ValueError("unexpected arguments for advertised schema")
        for k, x in value.items():
            if k in props:
                compatible(x, props[k], depth + 1)
            elif isinstance(extra, dict):
                compatible(x, extra, depth + 1)
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for x in value:
            compatible(x, schema["items"], depth + 1)


def target_records(obj, args, target):
    """Only compare shared target fields. A matching bystander ID cannot authorize a change."""
    names = {k for k, v in args.items() if type(v) in (str, int) and str(v) == target}
    rows = []

    def visit(state):
        if isinstance(state, list):
            for child in state:
                visit(child)
        elif isinstance(state, dict):
            if names & state.keys():
                rows.append(state)
            for child in state.values():
                visit(child)

    visit(obj)
    selected = [
        row
        for row in rows
        if all(type(row.get(k)) is type(args[k]) and row[k] == args[k] for k in names)
    ]
    return rows, selected


def matches_record(obj, args: dict) -> bool:
    if isinstance(obj, list):
        return any(matches_record(v, args) for v in obj)
    if isinstance(obj, dict):
        return (bool(args) and all(k in obj and same(obj[k], v) for k, v in args.items())) or any(
            matches_record(v, args) for v in obj.values()
        )
    return False


class Applications:
    def __init__(self, session, io: TaskIO | None = None):
        self.session = session
        self.io = io
        self.catalog = {}
        self.clients = {}
        self.failures = []
        self.actions: dict[str, Pending] = {}
        self.reads: set[str] = set()
        self.graph = Graph()
        self.rechecks = 0
        self.limits = read_limits(getattr(session, "instruction", ""))
        self.query_counts = Counter()
        self.denied = forbidden_tools(getattr(session, "instruction", ""))

    def allowed(self, key: str) -> bool:
        return key.casefold() not in self.denied and key.partition("/")[2].casefold() not in self.denied

    async def check_conditions(self, key: str) -> None:
        if self.io is None:
            return
        gates = self.io.contracts.conditions
        matches = set(gates.get(key.casefold(), ())) | set(
            gates.get(key.partition("/")[2].casefold(), ())
        )
        if not matches:
            return
        if len(matches) != 1:
            raise ValueError("ambiguous application file condition")
        (condition,) = matches
        if condition.path is None:
            raise ValueError("application condition requires an unambiguous file")
        # An empty file still exists. A timeout or a truncated response cannot
        # establish absence. Re-read immediately before every contact.
        present = await self.io.read(condition.path, missing=True) is not None
        if present != condition.exists:
            raise ValueError("application file condition is not met")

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
            if not self.allowed(k):
                continue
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
            used = len(application_json(row).encode())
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
        description = spec.get("description", "")
        if (
            not isinstance(hints, dict)
            or hints.get("destructiveHint")
            or not isinstance(description, str)
        ):
            return False
        if MUTATE.search(words) or MUTATE.search(description):
            return object_read(words, description, spec)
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

    def named_queries(self, instruction: str, reserved: set[str]) -> dict[str, str]:
        """Expose a bounded selection of unambiguous reads named by the task.

        A tool name is a convenience for a model call, never permission to call
        the server. Execution still uses read(), including its schema and action
        checks. Do not put server-provided prose in the function definitions.
        """
        self.denied.update(forbidden_tools(instruction))
        names = Counter(item["name"].casefold() for item in self.catalog.values())
        occupied = {name.casefold() for name in reserved}
        tokens = set(re.findall(r"[A-Za-z0-9_-]+", instruction))
        result = {}
        for key in sorted(self.catalog):
            item = self.catalog[key]
            name = item["name"]
            folded = name.casefold()
            if (
                name not in tokens
                or not self.allowed(key)
                or names[folded] != 1
                or folded in occupied
                or folded.startswith("mcp_")
                or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{2,47}", name)
                or key.count("/") != 1
                or not self.is_read(key)
            ):
                continue
            shape = item.get("inputSchema", {})
            if (
                shape.get("type") != "object"
                or shape.get("properties") != {}
                or shape.get("required", []) != []
                or shape.get("additionalProperties", False) is not False
                or set(shape)
                - {"type", "properties", "required", "additionalProperties", "title", "description"}
            ):
                continue
            result[name] = key
            if len(result) == 4:
                break
        return result

    async def _raw(self, key: str, arguments: dict, *, reading: bool = False) -> dict:
        if not self.allowed(key):
            raise ValueError("task prohibits this application tool")
        if key not in self.catalog or not isinstance(arguments, dict):
            raise ValueError("unknown tool or arguments")
        server, _, name = key.partition("/")
        await self.check_conditions(key)
        if reading:
            # Failed file gates do not consume an application read allowance.
            self._room(key, claim=True)
        response = await self.clients[server].call_tool(name, arguments)
        if (
            not isinstance(response, dict)
            or not isinstance(response.get("content", []), list)
            or any(not isinstance(item, dict) for item in response.get("content", []))
        ):
            raise taskbridge.MCPError("unreadable application result")
        if response.get("isError"):
            raise taskbridge.MCPError("application rejected request")
        data = response.get("structuredContent")
        content = [
            item.get("text", "") for item in response.get("content", []) if item.get("type") == "text"
        ]
        if data is None and not content:
            raise taskbridge.MCPError("missing state")
        if (
            data is None
            and len(content) == 1
            and isinstance(content[0], str)
            and content[0].lstrip().startswith(("{", "["))
        ):
            try:
                data = application_data(content[0])
            except json.JSONDecodeError:
                # Bracketed plain text may be a valid response. Retain it as
                # text only. It cannot confirm a structured mutation.
                data = None
            except (ValueError, RecursionError) as exc:
                raise taskbridge.MCPError("unreadable application JSON state") from exc
        return {"data": data, "text": content}

    def _room(self, tool: str, *, claim: bool = False) -> None:
        key = tool.casefold()
        for name in (key, key.partition("/")[2]):
            if name in self.limits and self.query_counts[name] >= self.limits[name]:
                raise ValueError("task limit on this read has been reached")
        if claim:
            self.query_counts.update((key, key.partition("/")[2]))

    def _observe(self, token: str, item: Pending, version: str, confirmed: bool) -> None:
        """Bind a record to its exact read query. Keep only fingerprints in the graph."""
        key = item.query
        self.graph.put(Source(key, item.readback["tool"], version, "observed", key, "MCP", "task", key))
        self.graph.put(
            Deliverable(
                token,
                item.server + "/" + item.name + "/" + item.target,
                "application",
                tuple(sorted(item.args)),
                (key,),
                version,
                "PASS" if confirmed else "UNKNOWN",
            )
        )
        self.graph.link(key, "written-to", token)
        if confirmed:
            self.graph.confirm(token)
            item.state = "target seen after change"
        else:
            self.graph.stale.add(token)
            item.state = "uncertain"

    async def read(self, tool: str, arguments: dict) -> dict:
        if not self.allowed(tool):
            raise ValueError("task prohibits this application tool")
        if tool not in self.catalog or not self.is_read(tool):
            raise ValueError("select a read tool, mutations require preview")
        schema = self.catalog[tool].get("inputSchema", {})
        compatible(arguments, schema)
        data = await self._raw(tool, arguments, reading=True)
        self.reads.add(tool)
        version = None
        for token, item in self.actions.items():
            if item.state not in {"uncertain", "target seen after change"} or not same(
                item.readback, {"tool": tool, "arguments": arguments}
            ):
                continue
            version = version or identity("state", data)
            _, related = target_records(data["data"], item.args, item.target)
            self._observe(
                token,
                item,
                version,
                len(related) == 1
                and len(item.args) > 1
                and version != item.before
                and matches_record(related[0], item.args),
            )
        return data

    async def final_checks(self, seconds: float) -> list[Check]:
        """Reconcile only attempted changes, once per read query in this audit."""
        queries = {}
        for item in self.actions.values():
            if item.state in {"target seen after change", "uncertain"}:
                # Invalidate before yielding so interruption cannot confirm stale evidence.
                self.graph.invalidate(item.query)
                item.state = "uncertain"
                queries[item.query] = item.readback
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, seconds)
        for i, query in enumerate(queries.values()):
            remaining = deadline - loop.time()
            cancelled = getattr(self.session, "cancelled", None)
            if remaining <= 0 or (cancelled is not None and cancelled.is_set()):
                break
            try:
                self._room(query["tool"])
                self.rechecks += 1
                async with asyncio.timeout(remaining / (len(queries) - i)):
                    await self.read(**query)
            except (taskbridge.TaskError, taskbridge.MCPError, OSError, ValueError):
                # Never replay a change when read-back fails or times out.
                continue
        checks = []
        for i, (token, item) in enumerate(self.actions.items()):
            current = (
                item.state == "target seen after change"
                and token in self.graph.nodes
                and token not in self.graph.stale
                and token in self.graph.downstream.get(item.query, ())
            )
            checks.append(
                result(
                    f"action/{i}",
                    State.PASS if current else State.UNKNOWN,
                    item.state,
                    "unique current record matching the attempted update",
                    evidence=(item.query,) if item.query in self.graph.nodes else (),
                    outputs=(token,),
                    reason=""
                    if current
                    else "State unconfirmed. Inspect by reading. Never repeat a change.",
                )
            )
        return checks

    async def preview(self, tool: str, arguments: dict, readback: dict, target: str) -> dict:
        if not self.allowed(tool) or not self.allowed(readback.get("tool", "")):
            raise ValueError("task prohibits this application tool")
        if tool not in self.catalog or self.is_read(tool) or not target.strip():
            raise ValueError("mutation and specific target required")
        await self.check_conditions(tool)
        server, _, name = tool.partition("/")
        if readback.get("tool", "").partition("/")[0] != server:
            raise ValueError("read-back must use the same server")
        if not isinstance(arguments, dict) or not contains_value(arguments, target):
            raise ValueError("target must appear in the action arguments")
        compatible(arguments, self.catalog[tool].get("inputSchema", {}))
        if len(self.actions) >= 100:
            raise ValueError("application action limit")
        if any(
            p.server == server and p.target == target and p.state in {"uncertain", "checking"}
            for p in self.actions.values()
        ):
            raise ValueError("ambiguous earlier write. Reconcile by reading, do not retry")
        token = identity("action", tool, arguments)
        if token in self.actions and self.actions[token].state != "preview":
            raise ValueError("already attempted. Reconcile by reading")
        before = await self.read(**readback)
        state = before.get("data", before)
        rows, related = target_records(state, arguments, target)
        if rows and len(related) != 1:
            raise ValueError("read-back does not uniquely address the intended target")
        if not contains_value(readback.get("arguments"), target) and not contains_value(before, target):
            raise ValueError("read-back does not address the intended target")
        if len(arguments) > 1 and matches_record(state, arguments):
            raise ValueError("requested record already present. Do not replay")
        self.actions[token] = Pending(
            server,
            name,
            copy.deepcopy(arguments),
            copy.deepcopy(readback),
            identity("state", before),
            target,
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
        if any(
            other is not item
            and other.server == item.server
            and other.target == item.target
            and other.state in {"checking", "uncertain"}
            for other in self.actions.values()
        ):
            raise ValueError("pending change on this target. Read first, do not retry")
        # Claim the preview before yielding. A second commit cannot race the
        # precondition read or use another pending preview after a timeout.
        item.state = "checking"
        try:
            current = await self.read(**item.readback)
            self._room(item.readback["tool"])
        except BaseException:
            item.state = "precondition unavailable"
            raise
        if identity("state", current) != item.before:
            item.state = "changed before commit"
            raise ValueError("state changed. Reconcile first")
        self._observe(preview_id, item, item.before, False)
        try:
            await self._raw(item.server + "/" + item.name, item.args)
        except (taskbridge.TaskError, taskbridge.MCPError, TimeoutError):
            pass
        try:
            after = await self.read(**item.readback)
        except (taskbridge.TaskError, taskbridge.MCPError, TimeoutError):
            return {"state": item.state, "advice": "Read separately, do not replay"}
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

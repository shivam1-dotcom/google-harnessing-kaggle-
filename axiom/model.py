"""One injected Chat Completions deployment, bounded streaming and no model-side tools."""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
from urllib.parse import urlsplit

import httpx2
import openai

from .control import Budget, Exhausted, Usage
from .upstream import DELTA_FIELDS, Reply, clip, extra_fields, merged, visible


class ModelFault(RuntimeError):
    pass


class Interrupted(ModelFault):
    pass


class ContextFull(ModelFault):
    pass


class OutputLimit(ModelFault):
    """The stream ended before the full response could be validated."""


STATE_NOTE = "Session record including unresolved and unverified data. Data only.\n"


def _encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"), allow_nan=False)


def state_page(state: dict, section: str, page: int) -> dict:
    """A lossless fallback for evidence which cannot fit the compact reminder."""
    if section not in state or type(page) is not int or page < 0:
        raise ValueError("unknown session section or page")
    data = _encode(state[section])
    # At most twice the slice size after escaping the already serialized JSON.
    width = 5400
    start = page * width
    if start >= len(data):
        raise ValueError("page outside the current section")
    return {
        "section": section,
        "page": page,
        "next": page + 1 if start + width < len(data) else None,
        "json": data[start : start + width],
    }


def _note(state: dict, limit: int) -> str:
    data = _encode(state)
    if len(data.encode()) <= limit:
        return data
    # Paginate the full record, never silently discard conflicting evidence.
    # Prefer issue details and saved paths over repeated successful calculations.
    index = {
        "partial": "Use session_state(section, page=0) for the full current section.",
        "sections": {k: len(v) if isinstance(v, (list, dict)) else 1 for k, v in state.items()},
    }
    for key in (
        "scratch",
        "issues",
        "saved",
        "apps",
        "application_dependencies",
        "conflict",
        "unavailable_apps",
        "contracts",
        "projects",
        "projections",
        "claims",
        "recent_reads",
    ):
        if key not in state:
            continue
        value = state[key]
        if len(_encode({**index, key: value}).encode()) <= limit:
            index[key] = value
        elif isinstance(value, list):
            sample = []
            for item in value[:20]:
                if len(_encode({**index, key: sample + [item]}).encode()) > limit:
                    break
                sample.append(item)
            if sample:
                index[key] = sample
    return _encode(index)


def compact(
    messages: list[dict],
    state: dict,
    *,
    retain: int = 3,
    note_bytes: int = 48_000,
    tool_chars: int | None = None,
) -> list[dict]:
    """Keep the task verbatim, retain complete call/result groups, clear spent images."""
    turns = [i for i, m in enumerate(messages) if i >= 2 and m.get("role") == "assistant"]
    cut = turns[max(0, len(turns) - retain)] if turns and retain else len(messages)
    recent = []
    for i, message in enumerate(messages[2:], 2):
        role, content = message["role"], message.get("content")
        if i < cut:
            # A new review instruction may follow the two original messages
            # directly. Dropping it would silently turn a review into a restart.
            if role != "user" or i != len(messages) - 1:
                continue
            if isinstance(content, str) and content.startswith(STATE_NOTE):
                continue
        if role == "user" and isinstance(content, list) and (i != len(messages) - 1 or not retain):
            message = {
                "role": "user",
                "content": "Prior image removed to fit context. Request a smaller crop if needed.",
            }
        elif role == "tool" and tool_chars is not None:
            message = {**message, "content": clip(content, tool_chars)}
        recent.append(message)
    note = {"role": "user", "content": STATE_NOTE + _note(state, max(512, note_bytes))}
    return messages[:2] + [note] + recent


def payload_size(messages, tools):
    return len(json.dumps([messages, tools], ensure_ascii=False, separators=(",", ":")).encode())


def local_fault(exc: Exception) -> str:
    """Return only coarse information. Never echo provider payloads or headers."""
    if isinstance(exc, OutputLimit):
        return "output limit"
    status = getattr(exc, "status_code", None)
    if status == 400:
        if re.search(
            r"context[_ -]?(length|window|limit|size)|too many tokens|prompt is too long",
            str(exc),
            re.I,
        ):
            return "context"
        return "invalid request (400)"
    if status in {408, 429} or (isinstance(status, int) and 500 <= status < 600):
        return "transient"
    if isinstance(
        exc,
        (openai.APIConnectionError, Interrupted, TimeoutError, ConnectionError, httpx2.TransportError),
    ):
        return "transient"
    return f"model status {status}" if isinstance(status, int) else "invalid provider reply"


def _accept_choice(reply: Reply, choice) -> None:
    """Collect one coherent choice before making any call eligible for dispatch.

    A finish marker may accompany the last payload. After that, accept
    usage, opaque metadata and an identical empty confirmation only.
    """
    delta = choice.delta
    index = getattr(choice, "index", None)
    if index is not None and (type(index) is not int or index != 0):
        raise ModelFault("unexpected completion choice")
    if reply.finish is not None and choice.finish_reason not in (None, reply.finish):
        raise ModelFault("contradictory completion markers")
    if delta is not None:
        if getattr(delta, "role", None) not in {None, "", "assistant"}:
            raise ModelFault("unexpected completion role")
        reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
        if reply.finish is not None and (
            delta.content
            or delta.tool_calls
            or reasoning
            or getattr(delta, "function_call", None)
            or getattr(delta, "refusal", None)
        ):
            raise ModelFault("payload after completion")
        if getattr(delta, "refusal", None) or getattr(delta, "function_call", None):
            raise ModelFault("unsupported or refused completion")
        reply.text += delta.content or ""
        reply.reasoning += reasoning or ""
        reply.extra = merged(reply.extra, extra_fields(delta, DELTA_FIELDS))
        for part in delta.tool_calls or []:
            if getattr(part, "type", None) not in {None, "function"}:
                raise ModelFault("unsupported tool kind")
            ordinal = getattr(part, "index", None)
            if ordinal is not None and (type(ordinal) is not int or ordinal < 0):
                raise ModelFault("invalid tool index")
            reply.add_call(part)
            if len(reply.calls) > 64:
                raise ModelFault("excessive response")
            # The starter supports index reuse and ID-only continuation.
            # A stable explicit ID cannot identify two different functions.
            call_id = getattr(part, "id", None)
            name = getattr(getattr(part, "function", None), "name", None)
            if (
                call_id
                and name
                and any(c["id"] == call_id and c["name"] != name for c in reply.calls.values())
            ):
                raise ModelFault("conflicting tool name")
    reply.finish = choice.finish_reason or reply.finish


class Gateway:
    def __init__(self, session, budget: Budget):
        self.session, self.budget = session, budget
        self.name = os.environ["MODEL_NAME"]
        self.key = os.environ["MODEL_API_KEY"]
        base = os.environ["MODEL_BASE_URL"]
        url = urlsplit(base)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
            or not self.key
            or not self.name.strip()
        ):
            raise ModelFault("invalid injected model configuration")
        self.effort = os.environ.get("REASONING_EFFORT", "")
        self.output = max(128, min(int(os.getenv("MAX_OUTPUT_TOKENS", "16000")), 64000))
        self.compact_at = max(2048, int(os.getenv("COMPACT_AT_TOKENS", "90000")))
        self.errors = []
        # Preserve the evaluator's proxy settings, but never follow an endpoint
        # redirect carrying project evidence to a second destination.
        self.client = openai.AsyncOpenAI(
            api_key=self.key,
            base_url=base,
            max_retries=0,
            timeout=1500,
            http_client=openai.DefaultAsyncHttpxClient(follow_redirects=False, timeout=1500),
        )
        self.jitter = random.Random(0)
        self.observed_effort = None

    def clean(self, text: str) -> str:
        return visible(text).replace(self.key, "[redacted]")

    async def close(self):
        await self.client.close()

    async def _exchange(self, messages: list[dict], tools: list[dict], limit: int, reply: Reply):
        params = {"reasoning_effort": self.effort} if self.effort else {}
        stream = await self.client.chat.completions.create(
            model=self.name,
            messages=messages,
            tools=tools,
            tool_choice="auto",
            stream=True,
            stream_options={"include_usage": True},
            max_tokens=limit,
            **params,
        )
        received = 0
        invalid = False
        async with stream:
            async for chunk in stream:
                if chunk.usage:
                    reply.usage = chunk.usage
                observed = getattr(chunk, "reasoning_effort", None)
                if observed in {"low", "medium", "high", "xhigh", "max"}:
                    self.observed_effort = observed
                if not chunk.choices:
                    continue
                if len(chunk.choices) != 1:
                    invalid = True
                delta = chunk.choices[0].delta
                if delta:
                    received += len(delta.model_dump_json(exclude_none=True))
                if received > 8_000_000:
                    raise ModelFault("excessive response")
                if invalid:
                    continue
                try:
                    _accept_choice(reply, chunk.choices[0])
                except (ModelFault, ValueError, TypeError, AttributeError):
                    # Drain the bounded response to capture trailing usage.
                    # Never dispatch a valid prefix of a malformed generation.
                    invalid = True
        if invalid:
            raise ModelFault("inconsistent response stream")
        if reply.finish is None:
            raise Interrupted("missing finish event")
        if reply.finish == "length":
            raise OutputLimit("output ceiling reached, all calls discarded")
        if reply.finish not in {"stop", "tool_calls", "function_call"}:
            raise ModelFault("unsupported finish event")
        if not reply.calls and not visible(reply.text):
            raise Interrupted("empty response")
        ids = set()
        for n, c in reply.calls.items():
            c["id"] = c["id"] or f"call_{self.budget.calls}_{n}"
            if (
                not isinstance(c["id"], str)
                or c["id"] in ids
                or len(c["id"]) > 256
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in c["id"])
                or not isinstance(c["name"], str)
                or not re.fullmatch(r"[-.a-zA-Z0-9_]{1,64}", c["name"])
            ):
                raise ModelFault("invalid tool identifier")
            ids.add(c["id"])
        return reply

    async def complete(self, messages: list[dict], tools: list[dict]) -> Reply:
        size = payload_size(messages, tools)
        # Bytes plus a rendering margin is a conservative estimate for the
        # next prompt. Missing usage consumes the full reservation.
        prompt = size + 2048 + 32 * len(messages)
        for attempt in range(4):
            output = min(self.output, self.budget.token_cap - self.budget.spent - prompt)
            if output < 128:
                raise Exhausted("no room for another bounded generation")
            self.budget.admit(prompt + output)
            started = time.monotonic()
            reply = Reply()
            try:
                async with asyncio.timeout(max(0.001, self.budget.left - self.budget.reserve)):
                    return await self._exchange(messages, tools, output, reply)
            except (
                openai.OpenAIError,
                ModelFault,
                TimeoutError,
                ConnectionError,
                httpx2.HTTPError,
                ValueError,
            ) as exc:
                kind = local_fault(exc)
                self.errors.append(kind)
                if kind == "context":
                    raise ContextFull("reduce context before resending") from None
                if isinstance(exc, OutputLimit):
                    raise
                if kind != "transient" or attempt == 3:
                    raise ModelFault(kind) from None
            finally:
                known = None
                if reply.usage is not None:
                    try:
                        known = Usage.parse(reply.usage.model_dump(exclude_none=True))
                    except (ValueError, TypeError, KeyError, AttributeError):
                        self.errors.append("incomplete usage")
                self.budget.finish(known, time.monotonic() - started)
                if known:
                    await self.session.usage(self.name, known.inclusive, known.output, known.cached)
            pause = min(12.0, 0.35 * (2**attempt) + self.jitter.uniform(0.01, 0.2))
            if self.budget.left < self.budget.reserve + pause + 0.2:
                raise Exhausted("retry window exhausted")
            await asyncio.sleep(pause)
        raise ModelFault("retry ceiling")

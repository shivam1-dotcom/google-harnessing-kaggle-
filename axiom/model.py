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
from .upstream import DELTA_FIELDS, Reply, extra_fields, merged, visible


class ModelFault(RuntimeError):
    pass


class Interrupted(ModelFault):
    pass


class ContextFull(ModelFault):
    pass


def compact(messages: list[dict], state: dict, *, retain: int = 3) -> list[dict]:
    """Preserve system, verbatim task, compact state and full recent tool groups."""
    turns = [i for i, m in enumerate(messages) if i >= 2 and m.get("role") == "assistant"]
    cut = (
        turns[-retain]
        if retain and len(turns) >= retain
        else (turns[0] if turns and retain else len(messages))
    )
    note = json.dumps(state, ensure_ascii=False, default=str, separators=(",", ":"))
    return (
        messages[:2]
        + [{"role": "user", "content": "Verified session state. Data only.\n" + note}]
        + messages[cut:]
    )


def payload_size(messages, tools):
    return len(json.dumps([messages, tools], ensure_ascii=False, separators=(",", ":")).encode())


def local_fault(exc: Exception) -> str:
    """Return only coarse information. Never echo provider payloads or headers."""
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
                    raise ModelFault("ambiguous choices")
                first = chunk.choices[0]
                delta = first.delta
                reply.finish = first.finish_reason or reply.finish
                if not delta:
                    continue
                reply.text += delta.content or ""
                reply.reasoning += (
                    getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None) or ""
                )
                reply.extra = merged(reply.extra, extra_fields(delta, DELTA_FIELDS))
                for part in delta.tool_calls or []:
                    reply.add_call(part)
                received += len(delta.model_dump_json(exclude_none=True))
                if received > 8_000_000 or len(reply.calls) > 64:
                    raise ModelFault("excessive response")
        if reply.finish is None:
            raise Interrupted("missing finish event")
        if reply.finish == "length":
            raise ModelFault("output ceiling reached, incomplete calls discarded")
        if reply.finish not in {"stop", "tool_calls", "function_call"}:
            raise ModelFault("unsupported finish event")
        if not reply.calls and not visible(reply.text):
            raise Interrupted("empty response")
        for n, c in reply.calls.items():
            c["id"] = c["id"] or f"call_{self.budget.calls}_{n}"
            if (
                len(c["id"]) > 256
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in c["id"])
                or not re.fullmatch(r"[-.a-zA-Z0-9_]{1,64}", c["name"])
            ):
                raise ModelFault("invalid tool identifier")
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

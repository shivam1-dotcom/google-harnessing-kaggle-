"""Dispatch is all-or-nothing at a streamed completion boundary."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openai.types.chat.chat_completion_chunk import ChatCompletionChunk

from axiom.control import Budget
from axiom.model import Gateway, ModelFault, OutputLimit
from axiom.upstream import Reply


def fragment(index=0, call_id="entry", name="read_file", args="", **extra):
    f = dict(arguments=args)
    if name is not None:
        f["name"] = name
    return dict(index=index, id=call_id, type="function", function=f, **extra)


def event(*parts, finish=None, choice=0, role=None, content=None, **extra):
    delta = dict(role=role, content=content, tool_calls=list(parts) or None, **extra)
    return ChatCompletionChunk.model_validate(
        dict(
            id="response",
            model="test",
            object="chat.completion.chunk",
            created=1,
            choices=[dict(index=choice, delta=delta, finish_reason=finish)],
            usage=None,
        )
    )


def usage():
    return ChatCompletionChunk.model_validate(
        dict(
            id="response",
            model="test",
            created=1,
            object="chat.completion.chunk",
            choices=[],
            usage=dict(
                prompt_tokens=131,
                completion_tokens=17,
                total_tokens=148,
                prompt_tokens_details=dict(cached_tokens=27),
            ),
        )
    )


class Stream:
    def __init__(self, events):
        self.events = events

    async def __aenter__(self):
        return self

    async def __aexit__(self, *errors):
        return None

    async def __aiter__(self):
        for item in self.events:
            yield item


def gateway(*events):
    obj = Gateway.__new__(Gateway)
    obj.name = "test"
    obj.output = 512
    obj.effort = ""
    obj.errors = []
    obj.budget = Budget(90, 100000)
    obj.session = SimpleNamespace(usage=AsyncMock())
    create = AsyncMock(return_value=Stream([*events, usage()]))
    obj.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return obj


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "how", ["interleaved", "index_reused", "name_repeated", "empty_terminal", "last_delta"]
)
async def test_preserve_routing_and_opaque_continuation(how):
    idx = 0 if how == "index_reused" else 1
    first = fragment(args='{"path":"', extra_content={"google": {"thought_signature": "bound"}})
    second = fragment(idx, "second", args='{"path":"')
    close_b = fragment(idx, "second", None, 'b.txt"}')
    close_a = fragment(0, "entry", "read_file" if how == "name_repeated" else None, 'a.txt"}')
    parts = [event(first, role="assistant"), event(second), event(close_b)]
    if how == "last_delta":
        parts.append(event(close_a, finish="tool_calls"))
    else:
        parts.extend([event(close_a), event(finish="tool_calls")])
    if how == "empty_terminal":
        parts.extend([event(finish="tool_calls"), event(extra_content={"trace": "opaque"})])
    worker = gateway(*parts)
    reply = await worker.complete([], [])
    assert isinstance(reply, Reply)
    calls = reply.message()["tool_calls"]
    assert [v["id"] for v in calls] == ["entry", "second"]
    assert [v["function"]["arguments"] for v in calls] == ['{"path":"a.txt"}', '{"path":"b.txt"}']
    assert calls[0]["extra_content"]["google"]["thought_signature"] == "bound"
    if how == "empty_terminal":
        assert reply.message()["extra_content"] == {"trace": "opaque"}
    worker.session.usage.assert_awaited_once_with("test", 131, 17, 27)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault",
    [
        [event(finish="tool_calls"), event(finish="stop")],
        [event(finish="length"), event(finish="tool_calls")],
        [event(finish="tool_calls"), event(content="late")],
        [event(finish="tool_calls"), event(fragment(1, "other", args="{}"))],
        [event(choice=1, content="other choice"), event(finish="tool_calls")],
        [event(fragment(1, "other", args="{}"), role="user"), event(finish="tool_calls")],
        [
            event(fragment(1, "other", args="{")),
            event(fragment(1, "other", "write_file", "}")),
            event(finish="tool_calls"),
        ],
        [event(role="assistant", refusal="cannot complete"), event(finish="stop")],
        [event(fragment(-1, "bad", args="{}")), event(finish="tool_calls")],
        [
            event(fragment(1, "call_1_2", args="{}"), fragment(2, None, args="{}")),
            event(finish="tool_calls"),
        ],
    ],
)
async def test_no_dispatch_of_a_valid_prefix_and_no_ambiguous_retry(fault):
    worker = gateway(
        event(fragment(0, "valid", "write_file", '{"path":"n.txt","content":"A"}')), *fault
    )
    with pytest.raises(ModelFault, match="invalid provider"):
        await worker.complete([], [])
    assert worker.budget.calls == 1 and worker.budget.spent == 148
    worker.session.usage.assert_awaited_once_with("test", 131, 17, 27)
    assert not worker.budget.reserved and not worker.budget.unreported
    assert worker.errors == ["invalid provider reply"]


@pytest.mark.asyncio
async def test_real_length_marker_still_has_a_separate_recovery_path():
    worker = gateway(event(fragment(args="{}"), finish="length"))
    with pytest.raises(OutputLimit):
        await worker.complete([], [])
    assert worker.errors == ["output limit"] and worker.budget.spent == 148

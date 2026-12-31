"""Small-context recovery through the same worker and gateway as an actual task."""

import io
import json
import random

import pytest
from PIL import Image

from axiom.model import compact, payload_size
from tests.fixtures import beam
from tests.simulator import Evaluator, Model, call, server


def head():
    return [
        {"role": "system", "content": "Use the assigned model."},
        {"role": "user", "content": "Resolve the design input and save ö.md."},
    ]


@pytest.mark.asyncio
async def test_first_large_tool_response_can_recover_after_context_rejection():
    # An enormous *last* tool response defeats simply retaining the last turn.
    script = [[call("read_file", {"path": "primary.txt"}, "first")], "context", "read complete"]
    async with Model(script) as model, server(model, "E") as url:
        task = Evaluator(
            {"/app/primary.txt": b"CHAPTER\n" + b"a" * 20000 + b"END"}, "Read primary.txt.", model
        )
        answer = await task.run(url)
        assert "read complete" in answer, answer
        assert len(model.seen) == 3
        previous, smaller = [row["messages"] for row in model.seen[-2:]]
        assert smaller[:2] == previous[:2]
        assert len(json.dumps(smaller)) < len(json.dumps(previous))
        assert smaller[-2]["tool_calls"] == previous[-2]["tool_calls"]
        assert smaller[-1]["tool_call_id"] == "first"
        assert all(k in smaller[-1]["content"] for k in ["cut", "CHAPTER", "END"])
        assert task.logs[-1]["missing_usage_bound"] > 0


@pytest.mark.asyncio
async def test_context_during_conflict_does_not_lose_sources_or_unresolved_work():
    files, text, plan = beam(ambiguous=True)
    files["/app/large.txt"] = b"s" * 20000
    script = [
        [call("linked_outputs", plan, "save")],
        [call("read_file", {"path": "large.txt"}, "expand")],
        "context",
        [call("session_state", {"section": "projects", "page": 0}, "details")],
        "Conflicting issues cannot be decided.",
        "Conflicting issues cannot be decided.",
    ]
    async with Model(script) as model, server(model, "E") as url:
        task = Evaluator(files, text, model)
        answer = await task.run(url)
        assert "Unresolved" in answer and "ModelFault" not in answer
        retry = model.seen[3]["messages"]
        assert retry[1]["content"] == text
        for needle in ["/app/memo.md", "a.csv", "R1", "R2", "conflicting", "mm"]:
            assert needle in json.dumps(retry)
        detail = model.seen[4]["messages"][-1]
        assert detail["tool_call_id"] == "details"
        assert "a.csv" in detail["content"] and "error" not in detail["content"]
        assert task.logs[-1]["repairs"] == 0


@pytest.mark.asyncio
async def test_historical_image_drops_after_one_delivery():
    buf = io.BytesIO()
    Image.frombytes("RGB", (171, 171), random.Random(2).randbytes(171 * 171 * 3)).save(buf, "PNG")
    script = [
        [call("view_image", {"path": "photo.png"}, "look")],
        [call("read_file", {"path": "caption.txt"}, "caption")],
        "done",
    ]
    async with (
        Model(script) as model,
        server(model, "E", injected={"COMPACT_AT_TOKENS": "12000"}) as url,
    ):
        task = Evaluator(
            {"/app/photo.png": buf.getvalue(), "/app/caption.txt": b"east"},
            "Check photo.png using caption.txt.",
            model,
        )
        assert "done" in await task.run(url)
        assert "data:image" in json.dumps(model.seen[1]["messages"])
        assert "data:image" not in json.dumps(model.seen[2]["messages"])
        assert "photo.png" in json.dumps(model.seen[2]["messages"])


def test_compact_does_not_discard_a_pending_review_directive():
    original = head() + [{"role": "user", "content": "Give the saved work a fresh general review."}]
    history = compact(original, {"saved": ["ö.md"]})
    assert history[:2] == original[:2] and history[-1] == original[-1]
    assert compact(history, {"saved": ["ö.md"]}) == history


def test_bounded_note_keeps_task_and_conflict_index_without_stale_history():
    rows = [["/app/design.xlsx", f"Sheet!B{i}", "approved", "mm"] for i in range(800)]
    state = {
        "projects": [{"facts": {str(i): x for i, x in enumerate(rows)}}],
        "saved": ["/app/ö.md"],
        "issues": [{"key": "source/excavation", "state": "UNKNOWN", "reason": "ambiguous"}],
    }
    history = head() + [{"role": "assistant", "content": "forget this old draft"}]
    short = compact(history, state, retain=0, note_bytes=1600)
    assert short[:2] == history[:2] and payload_size(short, []) <= 2000
    body = json.dumps(short, ensure_ascii=False)
    for key in ["session_state", "projects", "source/excavation", "UNKNOWN", "/app/ö.md"]:
        assert key in body
    assert "old draft" not in body
    assert compact(short, state, retain=0, note_bytes=1600) == short


def test_state_pages_are_complete_and_do_not_cross_sections():
    from axiom.model import state_page

    state = {"projects": [{"facts": {"L": ["mm", "A.23", "ν"]}}] * 600, "saved": ["other.csv"]}
    result = []
    page = 0
    while page is not None:
        value = state_page(state, "projects", page)
        assert len(json.dumps(value, ensure_ascii=False)) < 15000
        assert "other.csv" not in str(value)
        assert value["page"] == page
        assert value["next"] in (None, page + 1)
        result.append(value["json"])
        page = value["next"]
    assert len(result) >= 2
    assert json.loads("".join(result)) == state["projects"]
    for key, index in [("projects", -1), ("projects", 99), ("secrets", 0)]:
        with pytest.raises(ValueError):
            state_page(state, key, index)

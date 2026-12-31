"""Conditioned publication of a repeated measurement through the actual task bridge."""

from __future__ import annotations

import pytest

from axiom.checks import State
from axiom.requirements import Contracts
from axiom.transfer import Transfer
from tests.simulator import Evaluator, Model, call, server
from tests.test_readback_exit import Register

ASK = (
    "Read sensor_reference twice. If the results agree, write the exact returned code to spool.txt. "
    "Otherwise leave the filesystem unchanged and explain the disagreement."
)
KEY = "station/sensor_reference"


def task():
    t = Transfer.bind(Contracts.parse(ASK, "/app"), {"sensor_reference": KEY})
    assert t is not None
    return t


def reading(t, code):
    t.observe(KEY, {}, dict(text=[code], data=None), "")


def test_two_valid_readings_required_before_a_save():
    t = task()
    reading(t, "AR13")
    assert t.verify(b"AR13").state == State.UNKNOWN
    assert t.verify(None).state == State.UNKNOWN
    assert t.repair(None) is None
    reading(t, "AR13")
    assert t.verify(b"AR13").state == State.PASS
    assert t.verify(b"AR14").state == State.FAIL
    assert t.verify(None).state == State.FAIL
    assert t.repair(None) is None


def test_disagreement_proves_a_hold_instead_of_a_file():
    t = task()
    reading(t, "AR13")
    reading(t, "AR14")
    assert t.verify(None).state == State.PASS
    assert t.verify(b"AR13").state == State.FAIL
    assert t.verify(b"AR14").state == State.FAIL
    assert t.repair(None) is None
    assert any(r == "conflicts-with" for _, r, _ in t.graph.links)
    assert "AR13" not in str(t.graph.trace())
    assert "AR14" not in str(t.graph.trace())


def test_bad_payload_is_not_evidence_of_disagreement():
    t = task()
    reading(t, "AR13")
    reading(t, "too many words")
    assert t.verify(None).state == State.UNKNOWN
    assert t.verify(b"AR13").state == State.UNKNOWN
    assert t.repair(None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "values,send_early,should_save",
    [
        (["A-25", "A-26"], False, False),
        (["A-25", "A-25"], False, True),
        (["A-25", "A-26"], True, False),
        (["A-25", "A-25"], True, True),
    ],
)
async def test_model_cannot_commit_a_guess_or_an_unresolved_value(values, send_early, should_save):
    tool = Register(values)
    script = [[call("sensor_reference", {}, "one")]]
    if send_early:
        script.append([call("write_file", {"path": "spool.txt", "content": "A-25"}, "early")])
    script.extend(
        [
            [call("mcp_read", {"tool": KEY, "arguments": {}}, "two")],
            [call("write_file", {"path": "spool.txt", "content": "A-25"}, "final")],
            "done",
            "finished",
        ]
    )
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator({"/app/protected.txt": b"stable"}, ASK, model, apps=tool, real_storage=True)
        response = await ev.run(url)
    assert tool.reads == 2
    assert ev.memory.files["/app/protected.txt"] == b"stable"
    assert ev.memory.files.get("/app/spool.txt") == (b"A-25" if should_save else None)
    assert len(ev.memory.promoted) == int(should_save)
    if not should_save:
        assert "disagree" in response.lower()
    assert ev.logs[-1]["repairs"] == 0

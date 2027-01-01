"""Exercise the file contract independently of a checked arithmetic proposal."""

import asyncio
import secrets
from contextlib import asynccontextmanager

import pytest

from axiom.checks import State
from axiom.repair import Regression
from harness import Worker
from tests.memory import Memory
from tests.simulator import Evaluator, Model, call, server

IN = "/app/device.txt"
OUT = "/app/travel.txt"
DATA = {IN: b"initial: 80 mm\nfinal: 98 mm\n"}
START = "Read device.txt. From the two markers, determine the net travel. "
PLAIN = "Write the result in mm to travel.txt as a bare number with exactly two decimal places."
WITH_UNIT = "Save the distance in mm to travel.txt as a number and unit rounded to 2 decimal places."
GOOD = b"18.00\n"
BAD = b"Net travel = 18.0 mm\n"


@asynccontextmanager
async def session(monkeypatch, last=PLAIN, policy="E", start=START):
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("MODEL_NAME", "offline")
    monkeypatch.setenv("AXIOM_POLICY", policy)
    m = Memory(DATA)
    m.instruction = start + last
    m.workdir = "/app"
    m.mcp_servers = []
    m.time_left = lambda: 120
    m.log = lambda *a, **kw: asyncio.sleep(0)
    w = Worker(m)
    try:
        yield w, m
    finally:
        await w.gateway.close()


@pytest.mark.parametrize("policy", ["B", "C", "D", "E"])
@pytest.mark.parametrize("style", ["plain", "units"])
@pytest.mark.parametrize(
    "fault", ["precision", "units", "caption", "second-line", "non-number", "formula"]
)
@pytest.mark.asyncio
async def test_manual_file_gate_and_control(monkeypatch, policy, style, fault):
    suffix = "" if style == "plain" else " mm"
    text = {
        "precision": "18.0" + suffix,
        "units": "18.00 m" if suffix else "18.00 mm",
        "caption": "Travel 18.00" + suffix,
        "second-line": "18.00" + suffix + "\nConfirmed.",
        "non-number": "NaN" + suffix,
        "formula": "=98-80" + suffix,
    }[fault] + "\n"
    async with session(monkeypatch, PLAIN if not suffix else WITH_UNIT, policy) as (w, m):
        assert not w.quantity_contract
        if policy == "B":
            await w.dispatch("write_file", dict(path=OUT, content=text))
            assert m.files.get(OUT) == text.encode()
            return
        with pytest.raises(ValueError, match="numeric line"):
            await w.dispatch("write_file", dict(path=OUT, content=text))
        assert not w.io.written and not m.promoted and w.budget.first_valid is None
        assert not any(k == "write" for k, _ in m.requests)
        correct = "18.00" + suffix + "\n"
        await w.dispatch("write_file", dict(path=OUT, content=correct))
        assert m.files[OUT] == correct.encode() and m.files[IN] == DATA[IN]
        assert w.budget.first_valid is not None


@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.parametrize("suffix,data", [(PLAIN, GOOD), (WITH_UNIT, b"18.00 mm\r\n")])
@pytest.mark.asyncio
async def test_replacement_and_final_audit_keep_original_constraint(monkeypatch, policy, suffix, data):
    async with session(monkeypatch, suffix, policy) as (w, m):
        await w.save({OUT: data})
        assert m.files.get(OUT) == data
        previous = list(m.promoted)
        with pytest.raises((ValueError, Regression)):
            await w.save({OUT: BAD})
        assert m.promoted == previous and m.files[OUT] == data
        await w.dispatch("verify_file", dict(path=OUT))
        m.files[OUT] = BAD
        await w.audit()
        assert any(
            c.key == "numeric_line/" + OUT and c.state == State.FAIL and c.hard for c in w.checks
        )
        assert "All clear" not in w.closing("All clear")


def linked(text):
    return dict(
        inputs=[
            dict(key=k, value=x, unit="mm", sources=[dict(path=IN, field=k)])
            for k, x in [("initial", 80), ("final", 98)]
        ],
        calculations=[dict(key="travel", expression="final - initial", unit="mm")],
        outputs=[dict(path=OUT, text=text)],
    )


@pytest.mark.asyncio
async def test_linked_save_cannot_publish_a_format_error(monkeypatch):
    async with session(monkeypatch) as (w, m):
        with pytest.raises(ValueError, match="numeric line"):
            await w.dispatch("linked_outputs", linked("Travel = {{travel}} mm\n"))
        assert not m.promoted and OUT not in m.files
        await w.dispatch("linked_outputs", linked("{{travel:fixed2}}\n"))
        assert m.files[OUT] == GOOD and m.files[IN] == DATA[IN]


@pytest.mark.asyncio
@pytest.mark.parametrize("interface", ["full", "guided"])
async def test_rejected_first_line_gets_actionable_feedback_then_one_real_commit(interface):
    script = [
        [call("write_file", dict(path=OUT, content=BAD.decode()), "first")],
        [call("write_file", dict(path=OUT, content=GOOD.decode()), "corrected")],
        "Saved.",
        "Done.",
    ]
    async with (
        Model(script) as model,
        server(model, "E", injected={"AXIOM_INTERFACE": interface}) as url,
    ):
        run = Evaluator(DATA, START + PLAIN, model, real_storage=True)
        await run.run(url)
    second = model.seen[1]["messages"][-1]["content"]
    assert "numeric line" in second and "2 decimal places" in second and "no unit" in second
    assert [raw for _, target, raw in run.memory.promoted if target == OUT] == [GOOD]
    assert run.memory.files.get(OUT) == GOOD
    assert run.logs[-1]["check_failures"] == run.logs[-1]["unknown_checks"] == 0
    assert not run.logs[-1]["quantity_verified"]


@pytest.mark.asyncio
async def test_format_alone_cannot_validate_a_quantity(monkeypatch):
    async with session(monkeypatch) as (w, m):
        await w.save({OUT: b"99.00\n"})
        await w.audit()
        checks = [c for c in w.checks if c.key == "numeric_line/" + OUT]
        assert checks and all(c.state == State.PASS for c in checks)
        assert not w.quantity_verified
        assert "format only" in checks[-1].reason.lower()

"""Authored electrical balance data. The tests provide the model, limits and factors."""

import io
import random
import secrets
from decimal import Decimal, localcontext
from fractions import Fraction

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.engineering import invariant
from axiom.checks.feeder import Magnitude, predict
from axiom.project import complete
from axiom.repair import Regression
from harness import Worker
from tests.memory import Memory
from tests.simulator import Evaluator, Model, call, server

FIELDS = {
    "phases": "Phases",
    "power": "Total [kW]",
    "nominal": "Supply [V]",
    "pf": "Power factor",
    "current": "Line [A]",
    "length": "Run [m]",
    "r": "Resistance [ohm/km]",
    "x": "Reactance [ohm/km]",
    "drop": "Drop [V]",
    "limit": "Project max [%]",
    "ampacity": "Nominal [A]",
    "factor": "Factor",
}
METHOD = "balanced_three_phase"
SITE = "/app/circuits.xlsx"
OPTIONS = dict(
    path=SITE,
    columns=FIELDS,
    method=METHOD,
    applicable=True,
    expected_ids=["A03"],
    id_column="Circuit",
    sheet="Feeders",
)


def workbook(**edits):
    book = openpyxl.Workbook()
    page = book.active
    page.title = "Feeders"
    page.append(["Circuit", *FIELDS.values()])
    values = [3, 12, 400, 0.8, 21.650635, 100, 2, 1, 8.25, 3, 28, 0.8]
    row = dict(zip(FIELDS, values, strict=True))
    row.update(edits)
    page.append(["A03", *row.values()])
    out = io.BytesIO()
    book.save(out)
    book.close()
    return out.getvalue()


def test_exact_hard_bound_and_symmetric_tolerance():
    y = Magnitude(Fraction(2), Fraction(9, 4))
    assert str(y) == "7/2"
    assert y.at_most(Fraction(7, 2))
    assert not y.at_most(Fraction(7, 2) - Fraction(1, 10**87))
    assert not y.at_most(Fraction(-8))
    rel = Fraction(1, 100)
    for end in (Fraction(7, 2) * (1 - rel), Fraction(7, 2) / (1 - rel)):
        assert y.matches(end, rel)
    assert not y.matches(Fraction(7, 2) * (1 - rel) - Fraction(1, 10**76), rel)
    assert not y.matches(Fraction(7, 2) / (1 - rel) + Fraction(1, 10**76), rel)
    assert not Magnitude(Fraction(0), Fraction(0)).matches(Fraction(1, 10**57), rel)


def test_projected_line_current_and_voltage_drop_vs_decimal_forward_model():
    rng = random.Random(4026)
    with localcontext() as ctx:
        ctx.prec = 108
        for _ in range(512):
            power = Decimal(rng.randint(1, 1_000_000))
            voltage = Decimal(rng.randint(100, 19_000))
            pf = Decimal(rng.randint(1, 999)) / 1000
            r, x = [Decimal(rng.randint(1, 900)) / 10**6 for _ in range(2)]
            length = Decimal(rng.randint(1, 4000))
            root = Decimal(3).sqrt()
            amps = power / (root * voltage * pf)
            drop = root * amps * length * (r * pf + x * (1 - pf**2).sqrt())
            i, v = predict(
                dict(
                    power=Fraction(power),
                    nominal=Fraction(voltage),
                    pf=Fraction(pf),
                    r=Fraction(r),
                    x=Fraction(x),
                    length=Fraction(length),
                )
            )
            for exact, approx in ((i, amps), (v, drop)):
                assert exact.at_most(Fraction(approx + Decimal("1e-70")))
                assert not exact.at_most(Fraction(approx - Decimal("1e-70")))


@pytest.mark.parametrize(
    ("edits", "issue"),
    [
        ({"phases": 1}, "range"),
        ({"current": 21.653}, "current"),
        ({"drop": 8}, "drop"),
        ({"x": 0}, "drop"),
        ({"factor": 0.75}, "derated"),
        ({"limit": 2.06249}, "limit"),
        ({"pf": 0.9}, "current"),
    ],
)
def test_reopen_real_sheet_with_one_error(edits, issue):
    assert complete(invariant(workbook(), **OPTIONS))
    checks = invariant(workbook(**edits), **OPTIONS)
    assert any(c.state == State.FAIL and c.key.endswith("/A03/" + issue) for c in checks)


@pytest.mark.asyncio
async def test_retain_circuit_checks_and_detect_out_of_band_change(monkeypatch):
    monkeypatch.setenv("MODEL_NAME", "offline-no-inference")
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    store = Memory({})
    store.instruction = "Create circuits.xlsx with one balanced three-phase feeder on sheet Feeders."
    store.workdir = "/app"
    store.mcp_servers = []
    store.time_left = lambda: 120
    worker = Worker(store)
    raw = workbook()
    try:
        await worker.save({SITE: raw})
        reviewed = await worker.dispatch("check_table", OPTIONS)
        assert {c["state"] for c in reviewed["checks"]} == {State.PASS}
        for problem in [dict(drop=1), dict(factor=0.7), dict(phases=1)]:
            with pytest.raises(Regression):
                await worker.save({SITE: workbook(**problem)})
            assert store.files[SITE] == raw
        assert await worker.audit() == []
        store.files[SITE] = workbook(limit=2)
        issues = await worker.audit()
        assert any(e["key"].endswith("/A03/limit") and e["state"] == State.FAIL for e in issues)
        assert len(store.promoted) == 1
    finally:
        await worker.gateway.close()


@pytest.mark.asyncio
async def test_method_reachable_over_protocol_without_any_writes():
    raw = workbook(ampacity=25)
    script = [[call("check_table", OPTIONS, "circuit")], "The current exceeds the limit.", "End."]
    async with Model(script) as model, server(model, "E") as url:
        e = Evaluator(
            {SITE: raw},
            "Review circuits.xlsx using the balanced lagging three-phase line drop method. Report only.",
            model,
            real_storage=True,
        )
        await e.run(url)
    options = next(
        spec["function"]["parameters"]["properties"]
        for spec in model.seen[0]["tools"]
        if spec["function"]["name"] == "check_table"
    )
    assert METHOD in options["method"]["enum"]
    message = model.seen[1]["messages"][-1]["content"]
    assert "/A03/derated" in message and "FAIL" in message
    assert e.logs[-1]["check_failures"] > 0
    assert e.memory.files[SITE] == raw and not e.memory.promoted

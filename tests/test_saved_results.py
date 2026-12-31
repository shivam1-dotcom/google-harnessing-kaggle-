"""Recompute every requested formula, and independently inspect its saved answers."""

import io
import secrets
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.files import inspect_file
from axiom.checks.recalculation import RecalculationError, saved_reading
from axiom.project import complete
from axiom.repair import Regression
from harness import Worker
from tests.memory import Memory
from tests.test_saved_formulas import NS, OUT, question, sample, stamp

FORMULA = {"G2": {"expression": "=E2-F2", "value": 2.25}}
OPTIONS = {"sheet": "Balance", "formulas": FORMULA}


def change(raw, kind):
    out = io.BytesIO()
    with ZipFile(io.BytesIO(raw)) as source, ZipFile(out, "w") as target:
        for item in source.infolist():
            data = source.read(item)
            if item.filename.endswith("/sheet1.xml"):
                root = ET.fromstring(data)
                row = next(row for row in root.iter(NS + "row") if row.get("r") == "2")
                cell = next(c for c in row if c.get("r") == "G2")
                cache = cell.find(NS + "v")
                if kind == "duplicate":
                    ET.SubElement(cell, NS + "v").text = "4"
                elif kind == "alias":
                    twin = ET.fromstring(ET.tostring(cell))
                    row.insert(0, twin)
                elif kind == "missing":
                    cell.remove(cache)
                elif kind == "hidden":
                    cache.text = "2.25"
                    ET.SubElement(cache, NS + "v").text = "2.251"
                elif kind in ("str", "b", "e"):
                    cell.set("t", kind)
                    cache.text = {"str": "2.25", "e": "#N/A", "b": "1"}[kind]
                else:
                    cache.text = kind
                data = ET.tostring(root)
            target.writestr(item, data)
    return out.getvalue()


@pytest.mark.parametrize(
    "kind", ["alias", "duplicate", "hidden", "b", "str", "e", "NaN", "1e5000", "INF", "2_25", " "]
)
def test_ambiguous_data_cannot_justify_agreement(kind):
    raw = change(sample(displays={(1, "G2"): 2.25}), kind)
    formula = inspect_file(OUT, raw, **OPTIONS)[-1]
    assert formula.state == State.UNKNOWN
    assert formula.observed == "2.25"
    with pytest.raises(RecalculationError):
        saved_reading(raw, question(direct=True)["output"], cache={})


@pytest.mark.parametrize("kind", ["missing", "2.2500", "+2.25e+0"])
def test_recalculable_or_consistent_values_survive(kind):
    raw = change(sample(), kind)
    assert complete(inspect_file(OUT, raw, **OPTIONS))
    value = saved_reading(raw, question(direct=True)["output"], cache={})
    assert value.computed.exact == 2.25
    assert value.computed.display == (None if kind == "missing" else 2.25)


def test_exact_answer_cannot_hide_a_display_at_the_other_side_of_the_limit():
    raw = change(sample(), "2.25000000000000000000001")
    result = inspect_file(OUT, raw, **OPTIONS)[-1]
    assert result.state == State.UNKNOWN and "tolerance" in result.reason
    spec = FORMULA["G2"] | {"tolerance": "1e-23"}
    assert complete(inspect_file(OUT, raw, sheet="Balance", formulas={"G2": spec}))


@pytest.mark.parametrize("reverse", [True, False])
def test_memoized_results_retain_only_their_own_disagreements(reverse):
    book = openpyxl.Workbook()
    a = book.active
    a.title = "Totals"
    a.append(["=Price!A1", "=A1*2", "=C2+1", "=B1+C1", "=Price!A1+1"])
    a["C2"] = 11
    book.create_sheet("Price")["A1"] = "=2*3"
    expected = [6, 12, 12, 24, 7]
    spec = {
        c.coordinate: {"expression": c.value, "value": n} for c, n in zip(a[1], expected, strict=True)
    }
    if reverse:
        spec = dict(reversed(list(spec.items())))
    buf = io.BytesIO()
    book.save(buf)
    book.close()
    raw = stamp(buf.getvalue(), {(2, "A1"): "5"})
    checks = inspect_file(OUT, raw, sheet="Totals", formulas=spec)[-len(spec) :]
    assert len(checks) == len(spec)
    for cell, check in zip(spec, checks, strict=True):
        assert check.observed == str(spec[cell]["value"])
        assert check.state == (State.PASS if cell == "C1" else State.UNKNOWN)


@pytest.mark.parametrize("hidden", [True, False])
def test_stale_or_hidden_dependency_never_overrules_an_actual_wrong_result(hidden):
    raw = sample("=Readings!A3", hide=hidden, displays={(2, "A3"): 5})
    for target, expected in ((5, State.FAIL), (2.25, State.UNKNOWN)):
        spec = {"G2": {"expression": "=Readings!A3", "value": target}}
        result = inspect_file(OUT, raw, sheet="Balance", formulas=spec)[-1]
        assert result.state == expected and result.observed == "2.25"


@pytest.mark.asyncio
async def test_stale_result_cannot_be_promoted_or_replace_a_verified_file(monkeypatch):
    monkeypatch.setenv("MODEL_NAME", "offline")
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    m = Memory({})
    m.workdir = "/app"
    m.instruction = "Create balance.xlsx with the checked flow rates."
    m.mcp_servers = []
    m.time_left = lambda: 120
    w = Worker(m)
    try:
        await w.dispatch("verify_file", {"path": OUT, **OPTIONS})
        assert OUT in w.probes
        stale = sample(displays={(1, "G2"): 77})
        good = sample(displays={(1, "G2"): 2.25})
        with pytest.raises(Regression):
            await w.save({OUT: stale})
        assert OUT not in m.files and not m.promoted
        await w.save({OUT: good})
        with pytest.raises(Regression):
            await w.save({OUT: stale})
        assert len(m.promoted) == 1 and m.files[OUT] == good
        await w.audit()
        assert complete(w.checks)
    finally:
        await w.gateway.close()

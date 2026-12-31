"""Numerical agreement must never relax a separate project-supplied upper bound.

These are authored arithmetic exercises. No independent material data or code limits.
"""

import io
from decimal import localcontext
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.engineering import invariant
from axiom.project import complete
from tests.simulator import Evaluator, Model, call, server
from tests.test_discipline import data

METHOD = "two_wire_dc"
WIRE = "branch.csv"
UNITS = {"resistance_per_m": "ohm/km"}


def circuit(shown="4", amps="10", *, voltage="100", limit="4", factor="0.75"):
    return [amps, 100, 2, voltage, shown, limit, 20, factor]


def document(items, units=None):
    raw, fields = data(METHOD, items, units=units or UNITS)
    options = dict(
        method=METHOD, columns=fields, applicable=True, id_column="ID", expected_ids=list(items)
    )
    return raw, options


def verify(row, *, units=None, tolerance="0.000001"):
    content, options = document({"A": row}, units=units)
    values = invariant(content, WIRE, **options, tolerance=tolerance)
    return {c.key.rsplit("/", 1)[1]: c for c in values}


def expect(checks, fail=()):
    assert set(checks) == {"coverage", "drop", "derated", "limit"}
    assert {k for k, c in checks.items() if c.state == State.FAIL} == set(fail)
    assert all(c.state in {State.PASS, State.FAIL} for c in checks.values())
    assert complete(list(checks.values())) == (not fail)
    bound = checks["limit"]
    assert bound.hard and bound.unit == "%" and bound.tolerance == "0"


@pytest.mark.parametrize(
    "shown,amps,faults",
    [
        ("4", "10", ()),
        ("3.999999", "10", ()),
        ("4.000001", "10", ("limit",)),
        ("4", "10.000001", ("limit",)),
        ("4.000001", "10.000001", ("limit",)),
        ("4.000001", "9.999999", ("limit",)),
        ("3.999999", "10.000001", ("limit",)),
        ("4.00000000000000000000000000000001", "10", ("limit",)),
        ("4", "10.00000000000000000000000000000001", ("limit",)),
        ("3.99", "10", ("drop",)),
        ("4.1", "10", ("drop", "limit")),
        ("4", "9.8", ("drop",)),
        ("0", "0", ()),
        ("4", "10.1", ("drop", "limit")),
        ("6.4", "16", ("limit", "derated")),
    ],
)
def test_two_independent_limits(shown, amps, faults):
    with localcontext() as ctx:
        ctx.prec = 6
        values = verify(circuit(shown, amps))
        expect(values, faults)
        assert ctx.prec == 6


@pytest.mark.parametrize("relative", ["0", "1e-6", ".01"])
@pytest.mark.parametrize(
    "nominal,ceiling", [("4", "100"), ("8", "50"), ("100", "4"), ("320", "1.25"), ("4000", "0.1")]
)
@pytest.mark.parametrize("step", [-1, 0, 1])
def test_limit_is_independent_of_relative_agreement(nominal, ceiling, relative, step):
    shown = ["3.999999", "4", "4.000001"][step + 1]
    failures = []
    if relative == "0" and step:
        failures.append("drop")
    if step > 0:
        failures.append("limit")
    values = verify(circuit(shown, voltage=nominal, limit=ceiling), tolerance=relative)
    expect(values, failures)
    assert Fraction(values["limit"].observed) == 100 * max(Fraction(shown), Fraction(4)) / Fraction(
        nominal
    )


@pytest.mark.parametrize(
    "unit", ["current", "length", "nominal", "limit", "resistance_per_m", "drop", "factor"]
)
@pytest.mark.parametrize("above", [False, True])
def test_equivalent_units(unit, above):
    scaled = {
        "current": (0, "mA", "10000"),
        "length": (1, "km", ".1"),
        "resistance_per_m": (2, "ohm/m", ".002"),
        "nominal": (3, "kV", ".1"),
        "drop": (4, "mV", "4000.001" if above else "4000"),
        "limit": (5, "1", ".04"),
        "factor": (7, "%", "75"),
    }
    row = circuit("4.000001" if above else "4")
    index, label, value = scaled[unit]
    row[index] = value
    values = verify(row, units={**UNITS, unit: label})
    expect(values, ["limit"] if above else [])


@pytest.mark.parametrize(
    "row,failed",
    [
        (circuit("0", "0", limit="0"), []),
        (circuit("0.00001", "0", limit="0"), ["drop", "limit"]),
        (circuit(limit="3.99999999999999999999999999999999"), ["limit"]),
        (circuit(factor="0.5"), []),
        (circuit(factor="0.49999999999999999999999999999999"), ["derated"]),
        (circuit("4.000001", factor="0.49"), ["derated", "limit"]),
        (circuit("4.000001", limit="4.000001"), []),
    ],
)
def test_adjacent_boundaries(row, failed):
    expect(verify(row), failed)


@pytest.mark.parametrize(
    "field,bad",
    [
        (0, "-1"),
        (1, "-10"),
        (2, "-1"),
        (3, "0"),
        (3, "-10"),
        (5, "-1"),
        (5, "101"),
        (6, "-5"),
        (7, "0"),
        (7, "1.1"),
    ],
)
def test_invalid_data_remain_rejected(field, bad):
    row = circuit()
    row[field] = bad
    checks = verify(row)
    assert checks["range"].state == State.FAIL and not complete(list(checks.values()))


@pytest.mark.parametrize("mode", ["unit", "ids", "truncated", "unknown", "missing", "method"])
def test_missing_evidence(mode):
    raw, options = document({"A": circuit()})
    if mode == "unit":
        raw, options = document({"A": circuit()}, units={**UNITS, "drop": "A"})
    elif mode == "ids":
        options.pop("expected_ids")
    elif mode == "truncated":
        options["truncated"] = True
    elif mode == "unknown":
        options["applicable"] = None
    elif mode == "missing":
        options["columns"].pop("limit")
    elif mode == "method":
        options["method"] = "unavailable"
    results = invariant(raw, WIRE, **options)
    assert not complete(results) and any(r.state == State.UNKNOWN for r in results)


def test_only_affected_circuits_are_flagged():
    raw, opts = document(
        {
            "base": circuit(),
            "low": circuit("3.999999"),
            "reported": circuit("4.000001"),
            "computed": circuit("4", "10.000001"),
            "both": circuit("4.000001", "10.000001"),
        }
    )
    checks = invariant(raw, WIRE, **opts)
    assert {
        (c.key.rsplit("/", 2)[1], c.key.rsplit("/", 1)[-1]) for c in checks if c.state != State.PASS
    } == {("reported", "limit"), ("computed", "limit"), ("both", "limit")}


@pytest.mark.parametrize(
    "shown,invalid",
    [(4, False), ("=2+2", False), (3.999999, False), (4.000001, True), ("=4+1/1000000", True)],
)
def test_reopen_sheet(shown, invalid):
    import openpyxl

    _, options = document({"A": circuit()})
    book = openpyxl.Workbook()
    ws = book.active
    ws.title = "Runs"
    ws.append(["ID", *options["columns"].values()])
    ws.append(["A", 10, 100, 2, 100, shown, 4, 20, 0.75])
    buf = io.BytesIO()
    book.save(buf)
    book.close()
    values = invariant(buf.getvalue(), "branch.xlsx", **options, sheet="Runs")
    assert complete(values) == (not invalid)
    assert {c.key.rsplit("/", 1)[1] for c in values if c.state != State.PASS} == (
        {"limit"} if invalid else set()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.parametrize("shown,fail", [("4", False), ("4.000001", True)])
async def test_served_limit_shown_in_the_actual_review(policy, shown, fail):
    raw, opts = document({"S3": circuit(shown)})
    actions = [
        [call("check_table", dict(path=WIRE, **opts), "review")],
        "Report the results of the checks.",
        "Preserve any unresolved issue.",
    ]
    async with Model(actions) as model, server(model, policy) as url:
        received = Evaluator(
            {"/app/" + WIRE: raw},
            "Review branch.csv using the supplied two-wire DC method and stated limits. Do not modify it.",
            model,
            real_storage=True,
        )
        final = await received.run(url)
    assert not model.errors and len(received.completed) == 1
    answer = model.seen[1]["messages"][-1]["content"]
    assert "/S3/limit" in answer and ("FAIL" in answer) == fail
    assert bool(received.logs[-1]["check_failures"]) == fail
    assert ("Unresolved checks:" in final) == fail
    assert received.memory.files["/app/" + WIRE] == raw and not received.memory.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
async def test_served_valid_table_survives_an_edit_that_exceeds_limit(policy):
    raw, options = document({"R5": circuit()})
    bad, _ = document({"R5": circuit("4.000001")})
    actions = [
        [call("write_file", dict(path=WIRE, content=raw.decode()), "put")],
        [call("check_table", dict(path=WIRE, **options), "check")],
        [call("write_file", dict(path=WIRE, content=bad.decode()), "revise")],
        "Keep only the checked version.",
        "Review the stored file.",
    ]
    async with Model(actions) as model, server(model, policy) as url:
        received = Evaluator(
            {},
            "Write branch.csv and check the saved file against the project limits.",
            model,
            real_storage=True,
        )
        await received.run(url)
    assert not model.errors and len(received.completed) == 1
    assert received.memory.files["/app/" + WIRE] == raw
    assert received.logs[-1]["check_failures"] == 0
    assert "PASS" in model.seen[2]["messages"][-1]["content"]

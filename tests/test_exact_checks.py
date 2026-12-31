"""The arithmetic of a saved-table check must respect the stated tolerance."""

from decimal import Decimal, localcontext
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.engineering import invariant
from axiom.evidence import exact_unit
from tests.test_discipline import data


def check(method, values, *, rel="0", units=None, axis="frame", marker="site"):
    raw, columns = data(method, values, units=units)
    return invariant(
        raw,
        "study.csv",
        method,
        columns,
        applicable=True,
        id_column="ID",
        expected_ids=list(values),
        frame=marker,
        frame_column=axis,
        tolerance=rel,
    )


@pytest.mark.parametrize("power", [11, 29, 54, 86])
@pytest.mark.parametrize("sign", [-1, 1])
def test_net_flow_never_disappears_in_a_large_total(power, sign):
    high = 10**power
    with localcontext() as ctx:
        ctx.prec = 7
        for value in (sign, 0, -sign):
            results = check("mass_balance", {"flow": [0, 0, high + sign, high, value]})
            assert (results[-1].state == State.PASS) == (value == sign)
        assert ctx.prec == 7


@pytest.mark.parametrize("small", ["1e-20", "-1e-20", "1e-90", "-1e-90"])
def test_fractional_tolerance_does_not_hide_a_missing_signal(small):
    matched = check("steady_sensible_heat", {"mix": [0, 0, 1, 1, small, small]}, rel=".001")
    blank = check("steady_sensible_heat", {"mix": [0, 0, 1, 1, small, 0]}, rel=".001")
    assert all(check.state == State.PASS for check in matched)
    assert blank[-1].state == State.FAIL


@pytest.mark.parametrize(
    "v,valid",
    [
        ("0.999", True),
        ("0.9989999999999999999999999999999999", False),
        ("0.9990000000000000000000000000000001", True),
    ],
)
def test_boundary_is_inclusive_and_stable(v, valid):
    r = check("mass_balance", {"a": [1, 1, 2, 1, v]}, rel=".001")
    assert (r[-1].state == State.PASS) == valid


def test_cable_hard_limits_are_not_subject_to_relative_tolerance():
    row = ["1.00000000000000000000000000000001", 20, "0.005", 10, "0.2", 2, 2, "0.5"]
    r = check("two_wire_dc", {"test": row}, rel=".01")
    assert {c.key.split("/")[-1] for c in r if c.state == State.FAIL} == {"limit", "derated"}


@pytest.mark.parametrize("shift", [0, 10**32, -(10**65)])
def test_origin_invariance_and_a_small_moment_change(shift):
    r = check(
        "vertical_equilibrium", {"left": [shift, 2], "centre": [shift + 3, -5], "end": [shift + 5, 3]}
    )
    assert all(c.state == State.PASS for c in r)
    changed = check(
        "vertical_equilibrium", {"left": [shift, 2], "centre": [shift + 4, -5], "end": [shift + 5, 3]}
    )
    assert changed[-1].state == State.FAIL


def test_rounded_nonterminating_coefficients_must_not_change_verdict():
    with localcontext() as ctx:
        ctx.prec = 6
        assert exact_unit("m³/h")[0] == Fraction(1, 3600)
        assert exact_unit("mL/min")[0] == Fraction(1, 60_000_000)
        assert (
            exact_unit("psi")[0]
            == Fraction(Decimal("4.4482216152605")) / Fraction(Decimal("0.0254")) ** 2
        )
        assert exact_unit("cm^2")[0] == Fraction(1, 10000)
        r = check(
            "mass_balance",
            {"s": [1, 1, 11, 8, 3]},
            units={"inflow": "kg/h", "outflow": "kg/h", "storage_rate": "kg/h"},
        )
        assert all(c.state == State.PASS for c in r)
        v = check("two_support_actions", {"set": [1, 7, 1, 3, -3, -12, 0, 0, 0, 12, 3]})
        assert all(c.state == State.PASS for c in v)


@pytest.mark.parametrize("axis,name", [("ID", "item"), ("south [m]", "0")])
def test_distinct_coordinate_frame_is_required(axis, name):
    row = [0, 10, 0, 10, 1, 9, 1, 9, 1]
    r = check("rectangular_clearance", {"item": row}, axis=axis, marker=name)
    assert any(c.state == State.UNKNOWN for c in r)


@pytest.mark.parametrize("column", ["1e1000", "nan", "inf", "1_00", "0." + "1" * 101])
def test_rational_checks_keep_the_input_bounds(column):
    r = check("mass_balance", {"test": [0, 0, 11, 8, column]})
    assert any(c.state == State.UNKNOWN for c in r)


def test_scale_reuse_is_local_to_one_audit_and_never_reuses_an_observation(monkeypatch):
    from axiom.checks import engineering

    prior = engineering._scale
    requests = []

    def record(*key):
        requests.append(key)
        return prior(*key)

    monkeypatch.setattr(engineering, "_scale", record)
    rows = {str(i): [i, i, 10 + i, i, 10] for i in range(40)}
    assert all(c.state == State.PASS for c in check("mass_balance", rows))
    assert len(requests) == 5
    rows["39"][-1] = 11
    checks = check("mass_balance", rows)
    assert len(requests) == 10
    assert [c.key.rsplit("/", 2)[1] for c in checks if c.state == State.FAIL] == ["39"]


def test_companion_scale_must_still_be_read_for_each_record():
    head = b"id,t [s],sample [s],a,a_unit,b [kg/s],net [kg/s]\n"
    first = b"x,1,1,1000,g/s,0.25,0.75\n"
    second = b"y,2,2,1,kg/s,0.75,0.25\n"
    columns = {
        "time": "t [s]",
        "sample_time": "sample [s]",
        "inflow": "a",
        "outflow": "b [kg/s]",
        "storage_rate": "net [kg/s]",
    }

    def read(line):
        return invariant(
            head + first + line,
            "apply.csv",
            "mass_balance",
            columns,
            applicable=True,
            id_column="id",
            expected_ids=["x", "y"],
        )

    assert all(c.state == State.PASS for c in read(second))
    assert read(second.replace(b"kg/s", b"g/s"))[-1].state == State.FAIL
    for bad in (b"", b"0", b"mm/s", b"nan"):
        assert read(second.replace(b"kg/s", bad))[-1].state == State.UNKNOWN

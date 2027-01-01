"""Exact conversions and file checks on additional engineering dimensions."""

from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.evidence import UNITS, exact_convert, exact_unit
from axiom.requirements import Contracts
from tests.test_quantity_contract import accept, offer

SCALES = [
    ("t/km", "kg/m", 1),
    ("g/mm", "kg/m", 1),
    ("kg/ft", "kg/m", Fraction(1250, 381)),
    ("g/cm", "kg/m", Fraction(1, 10)),
    ("kg*m/s", "N*s", 1),
    ("kN*min", "N*s", 60000),
    ("N·h", "N*s", 3600),
    ("g*cm^2", "kg*m2", Fraction(1, 10000000)),
    ("kg*mm²", "kg*m2", Fraction(1, 1000000)),
    ("MPa*mm4", "N*m2", Fraction(1, 1000000)),
    ("kN*m²", "N*m2", 1000),
    ("mm/kN", "m/N", Fraction(1, 1000000)),
    ("ft/lbf", "m/N", Fraction("0.3048") / Fraction("4.4482216152605")),
    ("mm²/s", "m2/s", Fraction(1, 1000000)),
    ("cm²/h", "m2/s", Fraction(1, 36000000)),
    ("kg/(m*s)", "Pa*s", 1),
    ("g/(cm*min)", "Pa*s", Fraction(1, 600)),
    ("kJ/K", "J/K", 1000),
    ("Wh/K", "J/K", 3600),
    ("kW/K", "W/K", 1000),
    ("K/kW", "K/W", Fraction(1, 1000)),
]


@pytest.mark.parametrize("label,canonical,scale", SCALES)
def test_independent_scale_and_explicit_file_boundaries(label, canonical, scale):
    factor, dimensions, name = exact_unit(label)
    assert factor == scale and name == canonical
    assert exact_unit(canonical) == (1, dimensions, canonical)
    assert exact_convert(Fraction(29, 13), label, canonical) == Fraction(29, 13) * scale
    assert exact_convert(scale, canonical, label) == 1
    c = Contracts.parse(f"Write the reading in {label} to result.txt.", "/app")
    assert set(c.outputs) == {"/app/result.txt"} and not c.sources and not c.ambiguous


def test_all_primary_entries_have_single_canonical_dimension():
    for _, dimensions, canonical in UNITS.values():
        assert exact_unit(canonical) == (1, dimensions, canonical)


@pytest.mark.parametrize(
    "unit",
    [
        "kg/m*s",
        "kg/m/s",
        "kg.m/s",
        "m/N/K",
        "m//N",
        "K / kW * h",
        "°C/W",
        "J/°C",
        "lb/ft",
        "kg*m²/s/°C",
        "(N*m)2",
        "1/K*W",
        "Kg/m",
        "t/Km",
        "K/kwh",
        "W/K²",
        "g per m",
    ],
)
def test_dimension_registration_never_silently_repairs_ambiguous_units(unit):
    with pytest.raises(ValueError):
        exact_unit(unit)


@pytest.mark.parametrize(
    "a,b",
    [
        ("kg/m", "N/m"),
        ("kg/m", "kg/m2"),
        ("kg*m2", "N*m2"),
        ("Pa*s", "m2/s"),
        ("N*s", "J"),
        ("m/N", "N/m"),
        ("J/K", "J/kg/K"),
        ("K/W", "W/K"),
        ("W/K", "W/(m*K)"),
    ],
)
def test_physically_different_input_roles(a, b):
    with pytest.raises(ValueError):
        exact_convert(1, a, b)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "readings,formula,target,number",
    [
        ("length: 12 ft\nlineMass: 350 g/m", "lineMass * length", "kg", "1.28016"),
        ("force: 450 N\ntravel: 3.6 mm", "travel / force", "mm/kN", "8"),
        ("force: 4 kN\nduration: 0.12 s", "duration * force", "kg*m/s", "480"),
        ("mass: 12 kg\nradius: 400 mm", "mass*radius**2/2", "kg*m2", "0.96"),
        ("elasticity: 200000 MPa\ninertia: 3500000 mm4", "elasticity*inertia", "kN*m2", "700"),
        ("viscosity: 0.024 Pa*s\ndensity: 800 kg/m3", "viscosity/density", "mm2/s", "30"),
        ("area: 4 m2\ncoefficient: 75 W/(m2*K)", "area * coefficient", "W/K", "300"),
        ("capacity: 1.5 kJ/kg/K\nmass: 200 g", "mass * capacity", "J/K", "300"),
        ("drop: 22 K\nflow: 550 W", "drop/flow", "K/W", "0.04"),
    ],
)
async def test_exact_mixed_unit_calculation_through_readback(readings, formula, target, number):
    text = f"Read record.txt. Compute answer = {formula}. Write the result in {target} to check.txt as a number and unit."
    data = {"/app/record.txt": (readings + "\n").encode()}
    value, m = await offer(text, data)
    expected = f"{number} {target}\n".encode()
    assert value and value.expected == expected
    assert value.verify(f"{number} Hz\n".encode()).state is State.FAIL
    await accept(value)
    assert (
        m.files["/app/check.txt"] == expected and m.files["/app/record.txt"] == data["/app/record.txt"]
    )

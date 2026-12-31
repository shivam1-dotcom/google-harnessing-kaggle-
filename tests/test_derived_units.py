"""Metric and mixed-unit proofs using independently computed physical quantities."""

from decimal import Decimal as D

import pytest

from axiom.checks import State
from axiom.checks.engineering import measure
from axiom.checks.sources import read_primary, resolve
from axiom.evidence import Quantity, convert, evaluate, number, unit
from tests.memory import project


@pytest.mark.parametrize(
    ("value", "src", "target", "expected"),
    [
        ("2500000", "mm⁴", "cm4", "250"),
        ("0.021", "m^4", "mm4", "21000000000"),
        ("1", "ft³", "in3", "1728"),
        ("1", "in2", "mm²", "645.16"),
        ("1", "ft³/min", "L/s", "0.4719474432"),
        ("65", "L/min", "m3/h", "3.9"),
        ("1", "cm3", "mL", "1"),
        ("80", "km/h", "m/s", D(200) / 9),
        ("1000", "mm/s²", "m/s^2", "1"),
        ("1000", "kg/h", "kg/s", D(5) / 18),
        ("2.5", "kip/ft", "lbf/ft", "2500"),
        ("1", "kip/in²", "psi", "1000"),
        ("1", "MPa", "N/mm²", "1"),
        ("1", "N/m³", "kN/m3", ".001"),
        ("12", "kN · mm", "N*m", "12"),
        ("1", "mA/mm2", "A/m²", "1000"),
        ("1", "V*A", "W", "1"),
        ("1", "A*h", "A*s", "3600"),
        ("1", "mAh", "A*s", "3.6"),
        ("1", "kAh", "mAh", "1000000"),
        ("960", "A·s", "mA*min", "16000"),
        ("1", "Ah", "A*min", "60"),
        ("12", "Ah/s", "A", "43200"),
        ("1", "Wh", "J", "3600"),
        ("1", "MWh", "kWh", "1000"),
        ("1", "kW/m²", "W/m2", "1000"),
        ("1.5", "kW/(m*K)", "W/(m·K)", "1500"),
        ("0.5", "kW/(m²·K)", "W/(m2*K)", "500"),
        ("1", "kJ/(kg·K)", "J/kg/K", "1000"),
        ("1250", "g/L", "kg/m³", "1250"),
        ("1", "kN/m^2", "Pa", "1000"),
        ("600", "1/min", "Hz", "10"),
    ],
)
def test_dimension_and_scale(value, src, target, expected):
    result = convert(value, src, target)
    assert abs(result - D(expected)) <= max(abs(D(expected)), D(1)) * D("1e-24")
    assert abs(convert(result, target, src) - D(value)) <= max(D(value), D(1)) * D("1e-24")
    canonical = unit(src)[2]
    assert unit(canonical)[1] == unit(src)[1] and unit(canonical)[0] == 1


@pytest.mark.parametrize(
    "label",
    [
        "KWh",
        "MAh",
        "mah",
        "Ahh",
        "mA h",
        "Kg",
        "cm3/second",
        "lb",
        "gal/min",
        "kPa abs",
        "m//s",
        "kW/m2*K",
        "W/m/K",
        "cm/s/2",
        "m/s²/s",
        "kg m/s²",
        "kg*m/(s*)",
        "N/(m*K",
        "km * * h",
        "mm40",
        "mm^0",
        "m^-2",
        "1e3*m",
        "kVA",
        "m²+mm²",
        "degree C",
        "C",
        "°C",
        "°F",
        "m /SEC",
        "u" * 5000,
    ],
)
def test_reject_unsupported_or_ambiguous_units(label):
    with pytest.raises(ValueError):
        unit(label)


@pytest.mark.parametrize("value", ["6__5", "1,000", "NaN", "Infinity", "1 e-2", "  ", "1.2.3", "2 kN"])
def test_strict_numeric_source(value):
    with pytest.raises(ValueError):
        number(value)


def test_same_source_reconciles_aliases_but_never_wrong_dimensions():
    def reading(raw, path):
        return read_primary(raw.encode(), {"path": path, "field": "flow"})

    a = reading("flow: 2.5 L/s", "a.txt")
    b = reading("flow: 150 L/min", "b.txt")
    wrong = reading("flow: 150 kg/min", "c.txt")
    choice = resolve([a, b], "L/s")
    assert choice.state == State.PASS and choice.value == D("2.5")
    assert resolve([a, wrong], "L/s").state == State.UNKNOWN
    assert measure({"u [mm²]": 100, "u [mm²]_unit": "mm^2"}, "u [mm²]", "m2") == D("0.0001")
    with pytest.raises(ValueError):
        measure({"u [mm²]": 100, "u [mm²]_unit": "m²"}, "u [mm²]", "m2")


def test_rotational_stiffness_uses_fourth_power_and_moment_loading():
    def q(k, v, u):
        return Quantity(k, D(v), u, unit(u)[2])

    facts = {"E": q("E", "200", "GPa"), "I": q("I", "8000000", "mm4"), "L": q("L", "2", "m")}
    assert evaluate("E*I/L", facts, "kN*m") == D("800")
    with pytest.raises(ValueError):
        evaluate("E*I/L", facts, "kN")


def test_spaced_compound_scale_in_labelled_source_requires_a_whole_unit():
    locator = {"path": "note.txt", "field": "gradient"}
    printed = read_primary("gradient: −.9 kW / (m² · K)".encode(), locator)
    assert convert(printed.value, printed.unit, "W/(m2*K)") == D(-900)
    with pytest.raises(ValueError):
        read_primary(b"gradient: .9 kW pending approval", locator)


@pytest.mark.asyncio
async def test_derived_flow_units_can_correct_related_mass_and_not_a_separate_delivery():
    files = {
        "/app/reading.txt": b"status: approved\r\nflow: 150 L/min\r\n",
        "/app/air.txt": b"density: 1.2 kg/m3\n",
    }
    item, mem = project(files, "Read reading.txt and air.txt. Write duty.csv and tag.txt.", "E")
    await item.run(
        inputs=[
            {
                "key": "q",
                "value": 1.0,
                "unit": "L/s",
                "sources": [{"path": "reading.txt", "field": "flow"}],
            },
            {
                "key": "rho",
                "value": 1.2,
                "unit": "kg/m3",
                "sources": [{"path": "air.txt", "field": "density"}],
            },
        ],
        calculations=[{"key": "rate", "expression": "q*rho", "unit": "g/s"}],
        outputs=[
            {"path": "duty.csv", "rows": [["id", "Mass [g/s]"], ["R2", "{{rate}}"]]},
            {"path": "tag.txt", "text": "Density {{rho}} kg/m3"},
        ],
    )
    assert item.repairs == 1
    assert item.facts["q"].value == D("2.5") and item.facts["rate"].value == D("3")
    assert item.regenerated == ["/app/duty.csv"]
    assert all(c.state == State.PASS for c in item.checks)
    assert b"R2,3" in mem.files["/app/duty.csv"]

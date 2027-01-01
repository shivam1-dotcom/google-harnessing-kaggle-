"""Check bounded unit hints against an independent enumeration of exponents."""

from fractions import Fraction
from itertools import product
from math import prod

import pytest

from axiom.checks.arithmetic import evaluate_terms
from axiom.evidence import Quantity, evaluate_exact, expression
from axiom.symbols import choices
from tests.test_symbols import INSTRUCTION, ready


@pytest.mark.parametrize(
    "variables,target,expected",
    [
        ({"period": "min"}, "kHz", ["1/period"]),
        ({"edge": "cm"}, "mm2", ["edge**2"]),
        ({"side": "ft"}, "L", ["side**3"]),
        ({"radius": "mm"}, "m4", ["radius**4"]),
        ({"load": "ohm", "amps": "A"}, "W", ["load*amps**2"]),
        ({"voltage": "mV", "resistance": "ohm"}, "mW", ["voltage**2/resistance"]),
        ({"speed": "km/h", "mass": "g"}, "J", ["speed**2*mass"]),
        (
            {"pressure": "kPa", "density": "kg/m3", "gravity": "m/s2"},
            "mm",
            ["pressure/(density*gravity)"],
        ),
        ({"speed": "m/s", "gravity": "m/s2"}, "m", ["speed**2/gravity"]),
        ({"q": "kN/m", "span": "mm"}, "J", ["q*span**2"]),
        ({"load": "N", "length": "mm"}, "MPa", ["load/length**2"]),
        ({"mass": "t", "length": "mm"}, "kg/m3", ["mass/length**3"]),
        ({"k": "N/mm", "extension": "cm"}, "kJ", ["k*extension**2"]),
        ({"flow": "m3/h", "diameter": "in"}, "m/s", ["flow/diameter**2"]),
        ({"scale": "%", "displacement": "cm", "t": "min"}, "m/s2", ["displacement/t**2"]),
        ({"x": "m", "y": "cm"}, "m2", ["x*y"]),
        ({"a": "s", "b": "min"}, "Hz", ["1/a", "1/b"]),
        ({"a": "s", "b": "min", "c": "h", "d": "s", "e": "s"}, "Hz", []),
        ({"a": "s", "b": "s", "c": "s"}, "1", []),
        ({"power": "W", "length": "m"}, "kg", []),
        ({}, "Pa", []),
    ],
)
def test_dimensional_candidates(variables, target, expected):
    assert choices(variables, target) == expected


# Use only SI units here. Assign each variable a different prime. Its
# exponent in a product then identifies the term independently of spacing,
# operand order, parentheses or how the expression was generated.
DIM = {
    "m": (1, 0, 0, 0),
    "s": (0, 0, 1, 0),
    "kg": (0, 1, 0, 0),
    "Hz": (0, 0, -1, 0),
    "A": (0, 0, 0, 1),
    "N": (1, 1, -2, 0),
    "m/s": (1, 0, -1, 0),
    "m/s2": (1, 0, -2, 0),
    "J": (2, 1, -2, 0),
    "W": (2, 1, -3, 0),
    "Pa": (-1, 1, -2, 0),
    "kg/m3": (-3, 1, 0, 0),
    "m2": (2, 0, 0, 0),
    "m3": (3, 0, 0, 0),
    "m4": (4, 0, 0, 0),
    "V": (2, 1, -3, -1),
    "ohm": (2, 1, -3, -2),
}


def enumerate_terms(labels, primes, target):
    possible = []
    for powers in product(range(-4, 5), repeat=len(labels)):
        size = sum(map(abs, powers))
        if not 1 <= size <= 4:
            continue
        dims = tuple(sum(DIM[u][i] * p for u, p in zip(labels, powers, strict=True)) for i in range(4))
        if dims != DIM[target]:
            continue
        original = max(map(abs, powers)) == 1 and max(powers) == 1 and powers.count(-1) <= 1
        potential = prod(v**p for v, p in zip(primes, powers, strict=True))
        possible.append(((not original, size), potential))
    if not possible:
        return set()
    rank = min(pair[0] for pair in possible)
    best = {value for score, value in possible if score == rank}
    return best if len(best) <= 4 else set()


@pytest.mark.parametrize(
    "labels",
    [
        ("m", "s"),
        ("s", "A"),
        ("Pa", "kg/m3", "m/s2"),
        ("A", "ohm", "s"),
        ("m", "m", "m"),
        ("kg", "m", "s"),
        ("Hz", "m", "kg"),
        ("N", "m/s", "s"),
        ("s", "m/s2", "m/s"),
        ("V", "ohm", "A"),
        ("Pa", "N", "m2"),
    ],
)
def test_no_skipped_or_spurious_solutions(labels):
    primes = [Fraction(v) for v in [2, 3, 5][: len(labels)]]
    names = list("uvw")[: len(labels)]
    units = dict(zip(names, labels, strict=True))
    numbers = dict(zip(names, primes, strict=True))
    facts = {n: Quantity(n, None, u, u).with_exact(numbers[n]) for n, u in units.items()}
    for target in DIM:
        found = choices(units, target)
        measurements = set()
        for text in found:
            deps = expression(text)[1]
            actual = evaluate_exact(text, facts, target)
            assert actual == evaluate_terms(text, {v: (numbers[v], units[v]) for v in deps}, target)
            measurements.add(actual)
        assert len(measurements) == len(found)
        assert measurements == enumerate_terms(labels, primes, target)


@pytest.mark.asyncio
async def test_hints_never_supply_the_load_factor_or_execute_a_proposal():
    instruction = INSTRUCTION.replace("Area (m2),Mass [kg]", "Kinetic [J]")
    source = b"id,field,value,unit,revision,status\nNK2,speed,36,km/h,R,approved\nNK2,mass,20,kg,R,approved\n"
    p, m, form = await ready(source, instruction)
    description = form.schema["function"]["parameters"]["properties"]["kinetic"]["description"]
    assert "speed**2" in description and "mass" in description and "factors" in description
    assert "1000" not in description and "0.5" not in description
    assert not m.promoted and not p.facts
    p.plan(**form.compile({"kinetic": "mass * speed**2 / 2"}))
    await p.first_save(dependencies=form.versions)
    await p.audit()
    assert p.facts["kinetic"].magnitude == 1000
    assert m.files["/app/estimates.csv"].decode().splitlines()[-1] == "NK2,1000"
    assert not p.report()["unresolved"]

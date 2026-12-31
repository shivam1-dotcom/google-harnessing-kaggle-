"""Case-sensitive scales survive source resolution, calculation and final readback."""

from fractions import Fraction

import pytest

from axiom.evidence import exact_convert, exact_unit, unit
from tests.simulator import Evaluator, Model, call, server


@pytest.mark.parametrize(
    "symbol,exponent",
    [
        ("µΩ", -6),
        ("μΩ", -6),
        ("microohm", -6),
        ("mΩ", -3),
        ("mohm", -3),
        ("milliohms", -3),
        ("Ω", 0),
        ("ohms", 0),
        ("kΩ", 3),
        ("kohm", 3),
        ("kiloohms", 3),
        ("MΩ", 6),
        ("Mohm", 6),
        ("megohms", 6),
        ("GΩ", 9),
        ("gigaohm", 9),
    ],
)
def test_dimensions_and_exact_ratio(symbol, exponent):
    expected = Fraction(10) ** exponent
    assert exact_unit(symbol) == (expected, exact_unit("V/A")[1], "ohm")
    assert Fraction(unit(symbol)[0]) == expected
    assert exact_convert("0.0023", symbol, "mΩ") == expected * Fraction(23, 10)
    assert exact_convert("1", symbol + "/km", "ohm/m") == expected / 1000
    assert exact_convert("1", symbol + "*mA", "V") == expected / 1000


@pytest.mark.parametrize("bad", ["KΩ", "MOHM", "k", "M", "m", "Kohm", "k Ω", "OhmS", "kOhms DC"])
def test_no_case_folding_or_bare_prefix_as_resistance(bad):
    with pytest.raises(ValueError):
        exact_convert(1, bad, "ohm")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "load,reading,expected",
    [
        ("1.25 kohm", "2 mA", "2.5"),
        ("0.002 MΩ", "0.045 A", "90"),
        ("4 mohm", "45 A", "0.18"),
        ("27 μΩ", "2 A", "0.000054"),
    ],
)
async def test_explicit_voltage_drop_through_the_worker(load, reading, expected):
    prompt = (
        "Read bench.md. Calculate drop = shunt * current. "
        "Write drop in V to drop.txt as a number and unit."
    )
    src = f"shunt: {load}\ncurrent: {reading}\n".encode()
    async with (
        Model([[call("save_result", {}, "accept")], "Done."]) as model,
        server(model, "E") as url,
    ):
        run = Evaluator({"/app/bench.md": src}, prompt, model, real_storage=True)
        await run.run(url)
    assert run.logs[-1]["quantity_verified"]
    # Transaction staging and journal files live outside the delivery tree.
    saved = {p: b for p, b in run.memory.files.items() if not p.startswith("/tmp/axiom-")}
    assert saved == {"/app/bench.md": src, "/app/drop.txt": f"{expected} V\n".encode()}
    assert [(p, b) for _, p, b in run.memory.promoted] == [("/app/drop.txt", saved["/app/drop.txt"])]

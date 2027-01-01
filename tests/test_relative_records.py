"""A relative result stays attached to the selected issue on its record."""

from dataclasses import replace
from fractions import Fraction

import pytest

import taskbridge
from axiom.checks import State
from axiom.relative import relative
from tests.test_quantity_contract import accept, offer
from tests.test_relative_change import OUT, SCALED, SOURCE, TARGET, VALUES

TABLE = "/app/store.csv"
HEADER = "tag,initial [Wh],final [J],revision,status,supersedes\n"
OLD = "R-3,25,3600,A,approved,\n"
NEW = "R-3,5,14400,B,current,A\n"
RELATED = "R-03,500,9000,F,current,\n"
REQUEST = "Use store.csv. For tag R-3, calculate the percentage loss in energy from initial to final. "


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [OLD + RELATED + NEW, NEW + OLD + RELATED, RELATED + NEW + OLD])
@pytest.mark.parametrize("output", [SCALED, OUT])
@pytest.mark.parametrize("sep,ext", [(",", "csv"), ("\t", "tsv")])
async def test_selector_and_units_at_each_end(rows, output, sep, ext):
    table = TABLE.replace(".csv", "." + ext)
    data = (HEADER + rows).replace(",", sep).encode()
    text = REQUEST.replace(".csv", "." + ext) + output
    q, m = await offer(text, {table: data})
    assert q and q.spec.selector == ("tag", "R-3") and q.expected == b"20\n"
    assert set(q.versions) == {table}
    await accept(q)
    assert q.receipt() and m.files[table] == data
    assert m.promoted == [(1, TARGET, b"20\n")]
    for v in q.project.facts.values():
        if v.kind == "observed":
            assert len(v.lineage) == len(v.alternatives) == 1
    wrong = replace(q, spec=replace(q.spec, selector=("tag", "R-03")))
    assert not wrong.receipt() and wrong.verify(q.expected).state != State.PASS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rows",
    [
        OLD + NEW + NEW,
        OLD + NEW.replace("B,current,A", "B,current,"),
        OLD + NEW.replace("14400", ""),
        OLD + NEW.replace("14400", "unknown"),
        OLD + NEW.replace("14400", "19800"),
        NEW.replace("R-3", "r-3"),
        OLD + NEW + "R-3,20,1800,C,approved,A\n",
        RELATED,
    ],
)
async def test_no_fallback_to_earlier_or_similarly_named_record(rows):
    data = (HEADER + rows).encode()
    q, m = await offer(REQUEST + OUT, {TABLE: data})
    assert q is None and m.files == {TABLE: data} and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["older issue", "reordered", "equivalent", "new issue"])
async def test_version_checks_are_stronger_than_a_matching_result(what):
    rows = OLD + NEW + RELATED
    edits = {
        "older issue": rows.replace("25,3600", "24,3600"),
        "reordered": NEW + OLD + RELATED,
        "equivalent": rows.replace("5,14400", "10,28800"),
        "new issue": rows + "R-3,5,14400,C,current,B\n",
    }
    q, m = await offer(REQUEST + OUT, {TABLE: (HEADER + rows).encode()})
    m.files[TABLE] = (HEADER + edits[what]).encode()
    # The transaction helper refuses the write when the recorded digest
    # differs, including when the replacement has an identical percentage.
    with pytest.raises(taskbridge.TaskError, match="command failed, exit=1"):
        await accept(q)
    assert m.files[TABLE] == (HEADER + edits[what]).encode()
    assert not m.promoted and TARGET not in m.files and not q.receipt()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "direction,a,b,value",
    [
        ("decrease", "initial", "final", b"20\n"),
        ("drop", "initial", "final", b"20\n"),
        ("loss", "initial", "final", b"20\n"),
        ("reduction", "initial", "final", b"20\n"),
        ("rise", "final", "initial", b"25\n"),
        ("increase", "final", "initial", b"25\n"),
        ("gain", "final", "initial", b"25\n"),
    ],
)
@pytest.mark.parametrize("word", ["percent", "percentage"])
async def test_single_sentence_retains_both_roles(direction, a, b, value, word):
    text = f"Read data.txt. Write the {word} {direction} from {a} to {b} in % to result.txt as a bare number."
    q, m = await offer(text, {SOURCE: VALUES})
    assert q and q.expected == value
    await accept(q)
    assert q.receipt() and m.files[TARGET] == value
    for prefix in ("Do not write", "If authorized, write", "Never write"):
        hold, mem = await offer(text.replace("Write", prefix), {SOURCE: VALUES})
        assert not hold and not mem.promoted and mem.files == {SOURCE: VALUES}


@pytest.mark.parametrize(
    "metric,large,small,scale",
    [
        ("length", "km", "m", 1000),
        ("width", "m", "mm", 1000),
        ("height", "cm", "mm", 10),
        ("energy", "kWh", "J", 3600000),
        ("frequency", "kHz", "Hz", 1000),
        ("voltage", "V", "mV", 1000),
        ("pressure", "MPa", "Pa", 1000000),
        ("power", "kW", "W", 1000),
        ("force", "kN", "N", 1000),
        ("duration", "h", "s", 3600),
        ("volume", "m3", "L", 1000),
        ("mass", "kg", "g", 1000),
        ("current", "A", "mA", 1000),
    ],
)
def test_change_of_unit_does_not_change_percentage_or_direction(metric, large, small, scale):
    # Neither the answer nor the alternate units below use a production conversion function.
    method = f"Calculate the drop in {metric} from inlet to outlet as a percentage of inlet"
    law, _ = relative(method, OUT)
    for n in (0, 1, 3, 8, 10, 11):
        for x, y in ((large, large), (large, small), (small, large), (small, small)):
            fields = {
                "inlet": {"value": str(11 if x == large else 11 * scale), "unit": x},
                "outlet": {"value": str(n if y == large else n * scale), "unit": y},
            }
            expected = Fraction(100 * (11 - n), 11)
            assert law.confirms(fields, "%", expected)
            assert not law.confirms(fields, "%", expected + Fraction(1, 10**24))
            if n < 11:
                assert not law.confirms(fields, "%", -expected)

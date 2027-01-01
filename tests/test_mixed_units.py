"""Composite measurements keep their locator, components and graph dependencies."""

import json
from decimal import Decimal, localcontext
from fractions import Fraction

import pytest

import taskbridge
from axiom.checks import State
from axiom.checks.sources import read_primary
from axiom.io import sha
from axiom.project import complete
from axiom.repair import Regression
from tests.memory import project
from tests.test_quantity_contract import accept, offer

TASK = "Read timing.txt. Compute total = flow * elapsed. Write only the number in L to volume.txt."
FILE = "/app/timing.txt"
VOLUME = "/app/volume.txt"
READING = b"flow: 300 L/min\nelapsed: 12 min 40 s\n"
LOC = {"path": FILE, "field": "elapsed"}


@pytest.mark.asyncio
async def test_primary_reading_and_saved_result():
    item = read_primary(READING, LOC)
    assert item.unit == "s" and item.value == 760
    assert item.source.path == FILE and "line 2" in item.source.locator
    assert item.components == "12 min 40 s"
    q, mem = await offer(TASK, {FILE: READING})
    assert q
    displayed = json.loads(q.preview())["sources"]["elapsed"]
    assert displayed["unit"] == "s" and displayed["value"] == "760"
    assert displayed["components"] == [{"file": FILE, "printed": "12 min 40 s"}]
    assert not mem.promoted
    await accept(q)
    assert mem.files[VOLUME] == b"3800\n"
    assert mem.files[FILE] == READING and q.receipt()


@pytest.mark.parametrize(
    "raw,expected,unit",
    [
        ("0 h 0 min 5.075 s", "5.075", "s"),
        ("1 h 05 min", "65", "min"),
        ("20 h 04.2 s", "72004.2", "s"),
        ("1 min 0 s", "60", "s"),
        ("7 ft 0.375 in", "84.375", "in"),
        ("12 ft 11.99 in", "155.99", "in"),
        ("1 km 2 m", "1002", "m"),
        ("2 m 1 cm 7 mm", "2017", "mm"),
        ("19 m 1.5 mm", "19001.5", "mm"),
        ("5 cm 0.01 mm", "50.01", "mm"),
        ("2 t 10 kg 6 g", "2010006", "g"),
        ("2 kg 375 g", "2375", "g"),
        ("6 L 025 mL", "6025", "mL"),
        ("2345678901234 h 51 min 23.123456789 s", "8444444044445483.123456789", "s"),
    ],
)
def test_units_are_summed_exactly_even_in_a_low_precision_context(raw, expected, unit):
    with localcontext() as context:
        context.prec = 4
        item = read_primary(("elapsed: " + raw + "\n").encode(), LOC)
        assert item.unit == unit and item.value == Decimal(expected)
        assert item.components == raw


@pytest.mark.parametrize(
    "raw",
    [
        "1 h 60 min",
        "1 h 0 min 60.0 s",
        "8 min 80 s",
        "2 min 12 min",
        "5 h 2 s 1 min",
        "2.0 h 3 min",
        "1e2 h 1 s",
        "1 h 2e0 s",
        "2 h .5 s",
        "2 h 3. s",
        "1h 30min",
        "1 h: 2 min",
        "1 h + 3 min",
        "1 h -3 min",
        "-1 h 3 min",
        "+3 h 1 min",
        "1 h -0 min",
        "3 h 10 m",
        "30 m 4 s",
        "3 MIN 5 S",
        "5 m 10 g",
        "3 m 4 ft",
        "3 ft 1 cm",
        "9 ft 12 in",
        "8 in 0 ft",
        "1 kg 1500 g",
        "1 L 1000 mL",
        "50 L 4 ml",
        "1 m 100 cm",
        "2 m 01 cm 10 mm",
        "3 kg 0 g per day",
        "5 min 3 s min",
        "3 min 1 s (estimate)",
        "4 m 10 cm max",
        "1 h 2 min +/- 5 s",
        "1 h 1 min 1 s 1 ms",
        "1 h 2 min, previous",
        "1 h 30 min\nelapsed: 3 h",
        "1 h 5 min = 65 min",
        "1 h 2 s / 1",
        "1 h 2/3 min",
        "1 h 5 min 10 s # final",
        "1 h 0 s 1 s",
    ],
)
def test_no_silent_carry_sign_guess_dropped_note_or_partial_numeric_prefix(raw):
    with pytest.raises(ValueError):
        read_primary(("elapsed: " + raw + "\n").encode(), LOC)


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
async def test_revision_recalculates_only_affected_measurements(policy):
    task = (
        "Read duty.txt. Write the delivered volume to delivery.csv and note.md, "
        "and copy the flow to flow.txt."
    )
    source = "/app/duty.txt"
    raw = b"revision: S2\nstatus: approved\nflow: 12 L/min\nelapsed: 4 min 45 s\n"
    p, m = project({source: raw}, task, policy)
    p.plan(
        inputs=[
            dict(key=k, unit=unit, value=value, sources=[dict(path="duty.txt", field=k)])
            for k, unit, value in (("flow", "L/min", 12), ("elapsed", "s", 240))
        ],
        calculations=[dict(key="volume", expression="flow * elapsed", unit="L")],
        outputs=[
            dict(path="delivery.csv", rows=[["volume [L]"], ["{{volume}}"]]),
            dict(path="note.md", text="Delivered {{volume}} L"),
            dict(path="flow.txt", text="Rate {{flow}} L/min"),
        ],
    )
    await p.first_save()
    assert m.files["/app/note.md"] == b"Delivered 48 L\n"
    await p.audit()
    assert complete(p.checks) and p.facts["volume"].magnitude == Fraction(57)
    assert m.files["/app/delivery.csv"].endswith(b"57\n")
    assert m.files["/app/note.md"] == b"Delivered 57 L\n"
    assert m.files["/app/flow.txt"] == b"Rate 12 L/min\n" and m.files[source] == raw
    assert set(p.changed) == {"/app/delivery.csv", "/app/note.md"}
    assert ("/app/flow.txt" in p.regenerated) == (policy == "C")


@pytest.mark.asyncio
async def test_old_preview_cannot_survive_equal_value_relabel():
    q, mem = await offer(TASK, {FILE: READING})
    assert q and not mem.promoted
    mem.files[FILE] = READING.replace(b"12 min 40 s", b"760 s")
    assert q.current(FILE, sha(mem.files[FILE])).state == State.UNKNOWN
    with pytest.raises((Regression, taskbridge.TaskError)):
        await accept(q)
    assert not mem.promoted and VOLUME not in mem.files


def test_corrupted_conversion_table_cannot_change_a_record(monkeypatch):
    from axiom.evidence import UNITS

    _, dim, reference = UNITS["min"]
    monkeypatch.setitem(UNITS, "min", (Decimal("100"), dim, reference))
    with pytest.raises(ValueError, match="conversions disagree"):
        read_primary(READING, LOC)


@pytest.mark.parametrize("bad", ["previous", "proposed", "unapproved", "alternative"])
def test_qualifiers_are_never_removed_to_fit_a_record(bad):
    with pytest.raises(ValueError):
        read_primary(f"elapsed: 10 min 2.4 s {bad}".encode(), LOC)


def test_component_history_respects_the_explicit_replacement():
    from axiom.forms import catalogued, index

    p, _ = project({}, TASK.replace("timing.txt", "start.md and correction.md"))
    data = {
        "/app/start.md": b"elapsed: 7 min 2 s\nrevision: R1\nstatus: approved\n",
        "/app/correction.md": b"elapsed: 6 min 1 s\nrevision: R2\nstatus: current\nsupersedes: R1\n",
    }

    def decision():
        items, _ = catalogued(p.io.contracts, index(data), printed_units=True)
        (item,) = items.values()
        return item

    picked = decision()
    assert picked["components"] == [{"file": "/app/correction.md", "printed": "6 min 1 s"}]
    assert picked["value"] == "361" and picked["unit"] == "s"
    data["/app/correction.md"] = data["/app/correction.md"].replace(b"6 min 1 s", b"361 s")
    assert "components" not in decision()


@pytest.mark.parametrize("raw", ["1.5 kN / m", "3 W / (m * K)", "700 mA", "0.002 m3 / s"])
def test_ordinary_units_are_unchanged(raw):
    item = read_primary(("elapsed: " + raw).encode(), LOC)
    assert not item.components and item.unit == raw.split(maxsplit=1)[1]


@pytest.mark.asyncio
async def test_conflicting_records_do_not_generate_an_offer():
    data = {FILE: READING, "/app/timer.md": b"elapsed: 760.1 s\n"}
    q, mem = await offer(TASK.replace("timing.txt", "timing.txt and timer.md"), data)
    assert not q and not mem.promoted

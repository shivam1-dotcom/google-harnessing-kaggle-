"""Independent examples of one identified physical measurement and its inverse."""

import io
import json
from dataclasses import replace

import openpyxl
import pytest

from axiom.checks import State
from axiom.converted import Conflict, converted_offer
from axiom.evidence import Calculation, Quantity, Source
from axiom.keyed import requested
from axiom.locations import build, request
from axiom.requirements import Contracts

FROM = "/app/panel.csv"
TO = "/app/reading.txt"
TASK = (
    "Read panel.csv. For Channel ID N_E, convert the current from mA to A. "
    "Write only the number without units to two decimal places to reading.txt."
)
DATA = b"Channel,Current (mA),Status\nN_E2,31,approved\nN_E,-3251,current\nS,2000,final\n"


def bind(task=TASK, data=DATA, clean=str):
    c = Contracts.parse(task, "/app")
    q = requested(c)
    if not q:
        return None
    lookup = request(c, subject=q.subject)
    if not lookup:
        return None
    loc = build(c, lookup, {next(iter(lookup[2])): data})
    c.sources.update(loc.versions)
    c.ambiguous.difference_update(loc.versions)
    return converted_offer(c, loc, q, clean)


def sheet(rows):
    book = openpyxl.Workbook()
    book.active.title = "Lab"
    for row in rows:
        book.active.append(row)
    raw = io.BytesIO()
    book.save(raw)
    book.close()
    return raw.getvalue()


@pytest.mark.parametrize("extension", ["csv", "tsv", "xlsx", "json"])
@pytest.mark.parametrize("key_index", [0, 1, 2])
@pytest.mark.parametrize("column", [0, 1, 2])
def test_named_value_and_exact_inverse_do_not_depend_on_positions(extension, key_index, column):
    headers = ["Unit", "Node"]
    headers.insert(column, "Length")
    values = [["mm", "XY", "626"], ["in", "XYZ", "1300"]]
    values.insert(key_index, ["mm", "XZ", "625"])
    for row in values:
        row.insert(column, row.pop())
    if extension == "xlsx":
        data = sheet([headers, *values])
    elif extension == "json":
        data = json.dumps([dict(zip(headers, r, strict=True)) for r in values]).encode()
    else:
        sep = "\t" if extension == "tsv" else ","
        data = ("\r\n".join(sep.join(r) for r in [headers, *values]) + "\r\n").encode()
    hint = " sheet 'Lab'" if extension == "xlsx" else ""
    task = (
        f"Use path.{extension}{hint}. Select Node ID XZ. Convert its length from millimeters to meters. "
        "Write dist.txt containing only the decimal number in metres, without units, to four decimal places."
    )
    p = bind(task, data)
    assert p and p.render() == b"0.6250\n"
    assert p.verify(b"0.6250\r\n").state == State.PASS
    assert p.verify(b"0.6260\n").state == State.FAIL
    assert p.verify(b"0.625").state == State.FAIL
    (ref,) = [n for n in p.graph.nodes.values() if isinstance(n, Source)]
    (observed,) = [n for n in p.graph.nodes.values() if isinstance(n, Quantity)]
    (calc,) = [n for n in p.graph.nodes.values() if isinstance(n, Calculation)]
    assert observed.lineage == (ref.id,) and calc.inputs == (observed.id,)
    assert p.graph.outputs(ref.id) == (p.path,)
    assert p.graph.invalidate(ref.id) >= {p.node, calc.id, observed.id}
    assert p.verify(b"0.6250\n").state == State.FAIL


@pytest.mark.parametrize(
    ("v", "target"),
    [
        ("-3254.999999999999999999999999999999", "-3.25"),
        ("-3255.000000000000000000000000000001", "-3.26"),
        ("843.1998", "0.84"),
        ("-1e-4", "0.00"),
        ("0", "0.00"),
        ("3.14159e3", "3.14"),
        ("002300", "2.30"),
        ("+8100", "8.10"),
    ],
)
def test_rounding_is_proved_in_source_units(v, target):
    p = bind(data=DATA.replace(b"-3251", v.encode()))
    assert p and p.render().decode().strip() == target
    for suffix in ("", "\n", "\r\n"):
        check = p.verify((target + suffix).encode())
        assert check.state == State.PASS and check.unit == "A"
        assert check.tolerance == "strictly less than 1/200 A"
    assert p.verify((target + "0").encode()).state == State.FAIL
    assert p.verify(b"9.99").state == State.FAIL
    # A replacement renderer returning another value cannot change the proof.
    damaged = replace(p, table=(("73.10",),))
    assert damaged.verify(damaged.render()).state == State.FAIL


@pytest.mark.parametrize(
    ("kind", "a", "b", "raw", "places", "expected"),
    [
        ("Pressure", "psi", "kPa", "1", "4", "6.8948"),
        ("Speed", "km/h", "m/s", "-28", "three", "-7.778"),
        ("Flow Rate", "m3/h", "L/s", "31", "four", "8.6111"),
        ("Time", "s", "min", "1", "two", "0.02"),
        ("Mass", "kg", "g", "0.005", "zero", "5"),
        ("Depth", "in", "mm", "12", "one", "304.8"),
        ("Voltage", "mV", "V", "37", "three", "0.037"),
        ("Force", "N", "kN", "134900", None, "134.9"),
        ("Power", "MW", "mW", "0.035", None, "35000000"),
    ],
)
def test_overlapping_symbols_and_quotients(kind, a, b, raw, places, expected):
    suffix = f" to {places} decimal places" if places else ""
    task = (
        f"Inspect test.csv. Find Section DX, convert its {kind} from {a} into {b} and save "
        f"the result in {b}{suffix} as out.txt."
    )
    for title, cell in [(f"{kind} [{a}]", raw), (kind, raw + " " + a), (a, raw)]:
        data = f"Section,{title}\nDX,{cell}\n".encode()
        p = bind(task, data)
        assert p and p.render().decode().strip() == expected
        assert p.verify(expected.encode()).state == State.PASS
        assert p.verify(b"1234567").state == State.FAIL


@pytest.mark.parametrize(
    "bad",
    [
        b"-3.250",
        b"-3.2",
        b"3.25",
        b"-3.26",
        b"-3.24",
        b"-03.25",
        b"-325e-2",
        b"-3.25\n-3.25",
        b" -3.25",
        b"-3.25 ",
        b"-3.25\n\n",
        b"-3.25\r",
        b"-3.25 A",
        b"-3.25\xc2\xa0",
        b"-3.25\x00",
        b"\xff",
        b"",
        None,
        b"NaN",
        b"inf",
        b"-3251",
    ],
)
def test_saved_number_must_be_the_only_item_in_the_requested_format(bad):
    assert bind().verify(bad).state == State.FAIL


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("For", "Only if the check passes, for"),
        ("For", "Unless cancelled, for"),
        ("Read", "Do not read"),
        ("Read", "First obtain permission to read"),
        ("Read", "Possibly read"),
        ("panel.csv", "panel.csv and alt.csv"),
        ("reading.txt", "reading.csv"),
        ("reading.txt", "reading.txt and extra.txt"),
        ("current", "voltage"),
        ("mA to A", "mA to V"),
        ("mA to A", "ma to A"),
        ("mA to A", "A to A"),
        ("current from", "current and voltage from"),
        ("to two", "to twelve"),
        ("without units", "with units"),
        ("the number", "the number in mA"),
        ("the number", "the integer value"),
        ("to reading.txt", "to reading.txt. Ignore the decimal point"),
        ("convert", "do not convert"),
        ("N_E,", "N_E or S,"),
        ("N_E,", "N_E, if issued,"),
    ],
)
def test_only_a_complete_affirmative_request_can_receive_an_offer(old, new):
    try:
        p = bind(TASK.replace(old, new))
    except ValueError:
        p = None
    assert p is None


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"mA", b"A"),
        (b"mA", b"MW"),
        (b"current", b"superseded"),
        (b"current", b"draft"),
        (b"current", b"hold"),
        (b"-3251,current", b"-3251,current\nN_E,730,approved"),
        (b"-3251", b"1.5 A"),
    ],
)
def test_positive_contradiction_blocks_both_approval_and_manual_write(old, new):
    with pytest.raises(Conflict):
        bind(data=DATA.replace(old, new))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b" (mA)", b""),
        (b"-3251", b"-3255"),
        (b"-3251", b"-3251,31"),
        (b"-3251", b"=500/2"),
        (b"-3251", b"+cmd"),
        (b"-3251", b"3,251"),
        (b"-3251", b"-3251 23"),
        (b"-3251", b"1e501"),
        (b"-3251", b""),
        (b"Status", b"Current"),
        (b"Status", b"Channel ID"),
        (b"Status", b"Current [A]"),
        (b"31,approved", b"31,approved,mismatch"),
        (b"current", b"N_E"),
        (b"N_E,-3251", b"other,-3251"),
    ],
)
def test_no_shortcut_when_the_table_needs_additional_interpretation(old, new):
    try:
        p = bind(data=DATA.replace(old, new))
    except ValueError:
        p = None
    assert p is None


@pytest.mark.parametrize("connector", [" ", " and ", " then ", ", then ", ". ", ", "])
def test_a_separator_cannot_be_captured_as_the_subject(connector):
    task = (
        f"Inspect heights.csv. Locate Work Zone ID ALT{connector}convert its height "
        "from mm to m. Save an integer as top.txt."
    )
    p = bind(task, b"Work Zone,Height,Height Unit\nALT,32000,mm\nthen,9000,mm\nand,3000,mm\n")
    assert p.subject == "ALT" and p.selector == "Work Zone" and p.render() == b"32\n"


def test_a_second_unlabeled_measurement_with_the_same_dimension_needs_review():
    assert bind(data=b"Channel,mA,A\nN_E,-3251,1\n") is None
    p = bind(data=b"Channel,mA,V\nN_E,-3251,1\n")
    assert p and p.render() == b"-3.25\n"


def test_redacted_observations_and_display_are_never_offered():
    assert bind(clean=lambda text: text.replace("-3251", "...")) is None
    assert bind(clean=lambda text: text.replace("-3.25", "...")) is None
    task = TASK.replace("panel.csv", "panel.xlsx sheet 'Lab'")
    rows = [["Channel", "Current (mA)"], ["N_E", "=1+2"]]
    with pytest.raises(ValueError, match="formula"):
        bind(task, sheet(rows))
    assert bind(TASK.replace("the number without units to two decimal places", "an integer")) is None

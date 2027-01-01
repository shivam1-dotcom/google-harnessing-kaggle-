"""Single-line presentation guards deliberately make no physical inference."""

import pytest

from axiom.checks import State
from axiom.checks.numeric_format import NumericLine
from axiom.requirements import Contracts

OUT = "/app/y.txt"
LAST = "Write the result in kPa to y.txt as a bare number."


def infer(instruction):
    c = Contracts.parse(instruction, "/app")
    original = c.brief()
    shape = NumericLine.from_task(c)
    assert c.brief() == original
    return shape


@pytest.mark.parametrize(
    "instruction,symbol,places",
    [
        (LAST, "", None),
        ("How far did the carriage travel? Write the number in metres to y.txt.", "", None),
        ("Report the number and unit in kW to y.txt.", "kW", None),
        ("Save only the number to y.txt.", "", None),
        ("Store the value and unit in A to y.txt rounded to 3 decimal places.", "A", 3),
        ("Write the number only in m to y.txt to 1 decimal place.", "", 1),
        ("Read a.csv. Each row describes a shift. Find the maximum current. " + LAST, "", None),
        ("Write the voltage in V to y.txt as a number only.", "", None),
        ("Read notes.md. Write the magnitude in metres to y.txt as a number without a unit.", "", None),
        ("Save the distance in mm to y.txt as a bare number with exactly two decimal places.", "", 2),
        ("Write the time in s to y.txt as a number only rounded to zero decimal places.", "", 0),
        (
            "Read samples.md. Write the result to y.txt in MPa as a bare number to 8 decimal places.",
            "",
            8,
        ),
        ("Write the total to y.txt as a bare number.", "", None),
        ("Write the result in kN to y.txt as a number with its unit.", "kN", None),
        ("Save the result in N*m to y.txt as a number, one space and N*m.", "N*m", None),
        (
            "Read run.txt. Write the speed in m/s to y.txt as a number and unit rounded to one decimal place.",
            "m/s",
            1,
        ),
        (
            "Read run.txt. Calculate volume. Write the value in m3 to y.txt. The file must contain only the number.",
            "",
            None,
        ),
        (
            "Use inlet.md. Save the result in kg to y.txt. Use exactly three decimal places and no units.",
            "",
            3,
        ),
    ],
)
def test_bind_only_a_declared_requested_file(instruction, symbol, places):
    rule = infer(instruction)
    assert rule == NumericLine(OUT, symbol, places)
    rule.require({"/app/other.txt": b"this is a different artifact"})


@pytest.mark.parametrize(
    "instruction",
    [
        "Read y.txt as a bare number.",
        "Write the number and unit to y.txt.",
        "Write the number and unit in metres to y.txt.",
        "Report the number in kN to y.txt as a number and unit.",
        "Write the number and unit in kN to y.txt as a bare number.",
        "Write the number on each line. " + LAST,
        "Use no space between the value and its unit. Write the number and unit in kN to y.txt.",
        "Write the result in m to y.txt as a bare number?",
        "Include two columns. " + LAST,
        "Write positive numbers with a leading plus sign. " + LAST,
        "Write the result in m to y.txt.",
        "Include a sentence about the target in y.txt.",
        "Write the result in m to y.txt as a bare number with a comment.",
        "Write the result in m to y.txt as a bare number. Append an explanation.",
        "Write the result in m to y.txt as a bare number if approved.",
        "Write the result in m to y.txt as a number and unit or use an explanation.",
        "Write the result in mm to y.txt as a number, one space and m.",
        "Write the result in centimetres to y.txt as a number and unit.",
        "Write the result in madeup to y.txt as a number and unit.",
        "Write the result to y.txt as a number with its unit.",
        "Write each height in mm to y.txt as a bare number.",
        "Write one measure per site in mm to y.txt as a bare number.",
        "Write both results in mm to y.txt as a bare number.",
        "Write all values in kPa to y.txt as a bare number.",
        "Write the result in mm to y.txt as a bare number given a standard deviation.",
        "Read y.txt. " + LAST,
        "Do not write y.txt. " + LAST,
        "No file writes allowed. " + LAST,
        "Write other.txt. " + LAST,
        "Use a comma for the decimal mark. " + LAST,
        "Keep three significant figures. " + LAST,
        "For example, " + LAST,
        "If an input is absent, reply HOLD. " + LAST,
        "Write a number for each row. " + LAST,
        "Use one line per sensor. " + LAST,
        "Report a value for each location. " + LAST,
        "Use one entry per inspection. " + LAST,
        "Give a number on its own line for each instrument. " + LAST,
        "Write the result in m to y.csv as a bare number.",
        "Write the result in m to y.zip as a bare number.",
        "Write the result in mm to y.txt as a bare number rounded to 12 decimal places.",
    ],
)
def test_ambiguous_or_different_output_keeps_general_review(instruction):
    assert infer(instruction) is None


@pytest.mark.parametrize(
    "raw", [b"0", b"-0", b"1\r\n", b"+8.1\n", b".125", b"+.0", b"-1.14e-08", b"251E+2", b"12."]
)
def test_plain_line_without_a_fixed_precision(raw):
    shape = NumericLine(OUT, "", None)
    assert shape.matches(raw)
    assert shape.check(raw).state == State.PASS
    assert not shape.matches(raw + b"\n1")


@pytest.mark.parametrize(
    "raw",
    [
        None,
        b"",
        b"\n",
        b"00 01",
        b"23\n\n",
        b"2.31\nmore",
        b"12.8\r",
        b"1\r2",
        b"1.2.3",
        b"one",
        b"1.2e",
        b"5e+-4",
        b"1.0 mm",
        b"=9+2",
        b"NaN",
        b"Inf",
        b"+",
        b".",
        b"0\x00",
        b"\xff",
        "０.５".encode(),
        "⌀3".encode(),
        b"1,200",
        b" 9.9",
        b"9.9 ",
    ],
)
def test_bad_readback_has_a_local_reason_without_echoing_file_data(raw):
    shape = NumericLine(OUT, "", None)
    check = shape.check(raw)
    assert check.hard and check.state == State.FAIL
    assert check.outputs == (OUT,) and check.observed == "missing or incompatible line"
    assert "no unit" in check.reason


@pytest.mark.parametrize("digits", range(10))
def test_decimal_places_and_unit_case_are_literal(digits):
    shape = NumericLine(OUT, "kPa", digits)
    body = b"-22" + (b"." + b"0" * digits if digits else b"")
    assert shape.matches(body + b" kPa\n") and shape.matches(body + b" kPa\r\n")
    for suffix in [b" KPa", b" Pa", b"  kPa", b"kPa", b"\tkPa", b" kPa ", b"", b" kPa\n\n"]:
        assert not shape.matches(body + suffix)
    assert not shape.matches(b"-2.2E1 kPa")
    assert not shape.matches(body + (b"0" if digits else b".0") + b" kPa")

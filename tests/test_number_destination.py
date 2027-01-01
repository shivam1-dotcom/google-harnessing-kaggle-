"""A complete file request places a unitless line before its destination."""

import pytest

from axiom.checks.numeric_format import NumericLine
from axiom.requirements import Contracts

SOURCE = "/app/curves.txt"
DEST = "/app/raw/Trial-A.md"
EXAMPLE = "the reference flow in L/min as a bare number in raw/Trial-A.md"


def parse(text):
    return Contracts.parse(text, "/app")


@pytest.mark.parametrize("verb", ["Report", "Enter", "Write", "Save", "Put", "Store", "Record"])
@pytest.mark.parametrize(
    "wording",
    [
        "the reference flow in L/min as a bare number in",
        "the offset in mm as a number alone to",
        "its area in square metres as a number only into",
        "the sampled mass in grams as a number without a unit in",
    ],
)
@pytest.mark.parametrize("precision", ["", " rounded to 3 decimal places"])
def test_format_before_path(verb, wording, precision):
    task = f"Read curves.txt. {verb} {wording} raw/Trial-A.md{precision}."
    c = parse(task)
    assert set(c.outputs) == {DEST} and c.outputs[DEST].strength == "hard"
    assert c.sources == {SOURCE} and not c.apps and not c.denied
    assert c.permit("raw/Trial-A.md") == DEST
    expected = NumericLine(DEST, "", 3 if precision else None)
    assert NumericLine.from_task(c) == expected
    assert expected.matches(b"-12.360\n")
    assert expected.matches(b"12.36") == (not precision)
    assert not expected.matches(b"-12.360 g\n")
    assert not expected.matches(b"Answer = -12.360\n")
    assert not expected.matches(b"12.360\n0.000\n")


@pytest.mark.parametrize("verb", ["Report", "Enter"])
@pytest.mark.parametrize(
    "bad",
    [
        "Please ask them to {v} " + EXAMPLE,
        "The {v} " + EXAMPLE + " is archived",
        "Do not {v} " + EXAMPLE,
        "Never {v} " + EXAMPLE,
        "If permitted, {v} " + EXAMPLE,
        "You may {v} " + EXAMPLE,
        "For example, {v} " + EXAMPLE,
        "Read raw/Trial-A.md. {v} " + EXAMPLE,
        "Do not open raw/Trial-A.md. {v} " + EXAMPLE,
        "{v} the reference flow in L/min in raw/Trial-A.md",
        "{v} the reference flow in L/min as a number alone from raw/Trial-A.md",
        "{v} the reference flow in imaginaryunits as a bare number in raw/Trial-A.md",
        "{v} if needed in kW as a bare number in raw/Trial-A.md",
        "{v} the pressure in kPa as a bare number in raw/Trial-A.md for comparison only",
        "{v} the previous and current mass in kilograms as a bare number in raw/Trial-A.md",
        "{v} the reading taken from curves.txt in kg as a bare number in raw/Trial-A.md",
        "{v} the ratio in mm as a bare number in raw/Trial-A.md or other.md",
        "{v} in raw/Trial-A.md",
    ],
)
def test_nouns_conditions_and_read_paths_do_not_gain_write_authority(verb, bad):
    c = parse(bad.format(v=verb) + ".")
    assert DEST not in c.outputs
    assert NumericLine.from_task(c) is None


@pytest.mark.parametrize("prefix", ["Never", "Do not", "You must not", "Don't"])
@pytest.mark.parametrize("verb", ["report", "enter"])
def test_explicit_denial_survives_a_later_instruction(prefix, verb):
    c = parse(f"{prefix} {verb} {EXAMPLE}. Write a result to raw/Trial-A.md.")
    assert DEST in c.denied
    assert NumericLine.from_task(c) is None
    with pytest.raises(ValueError):
        c.permit("raw/Trial-A.md")

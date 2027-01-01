"""The last sentence can refine display, never authority or arithmetic."""

import pytest

from axiom.reductions import destination_line
from tests.test_quantity_contract import accept, offer

SRC = "/app/section.txt"
END = "/app/length.txt"
DATA = {SRC: b"start: 1 ft\nmid: 60 in\nend: -0.9144 m\n"}
PROMPT = "Read section.txt. Write the {} of start, mid and end in {} to length.txt{}."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,want", [("sum", "3.00"), ("average", "1.00"), ("arithmetic mean", "1.00")]
)
@pytest.mark.parametrize(
    "fmt,show",
    [
        (" as a number followed by one space and ft", True),
        (" as a number, one space, then ft", True),
        (" as a number, a space and ft", True),
        (". Include a number followed by a single space and ft", True),
        (" as a number with its unit", True),
        (" as a number and unit", True),
        (" as a bare number", False),
        (" as a number without units", False),
        (" as a number only", False),
        (". Use a number with no unit", False),
    ],
)
async def test_list_preserves_method_and_uses_requested_precision(method, want, fmt, show):
    text = PROMPT.format(method, "ft", fmt + " rounded to two decimal places")
    q, m = await offer(text, DATA)
    assert q is not None and q.spec.places == 2
    assert q.spec.reduction.names == ("start", "mid", "end")
    expected = (want + (" ft" if show else "") + "\n").encode()
    assert q.expected == expected
    await accept(q)
    assert m.files[END] == expected and m.files[SRC] == DATA[SRC]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,source,want",
    [
        ("feet", "3048 mm", "10"),
        ("foot", "12 in", "1"),
        ("inch", "25.4 mm", "1"),
        ("inches", "-1 ft", "-12"),
        ("square feet", "144 in2", "1"),
        ("square inches", "2 ft2", "288"),
        ("cubic foot", "1728 in3", "1"),
        ("cubic inches", "1 ft3", "1728"),
        ("hectares", "10000 m2", "1"),
        ("tonnes", "1000 kg", "1"),
        ("square kilometres", "1000000 m2", "1"),
        ("ampere-hours", "6000 mAh", "6"),
        ("milliampere-hours", "2 Ah", "2000"),
        ("kiloampere-hours", "2000 Ah", "2"),
        ("megawatt-hours", "2000 kWh", "2"),
        ("hertz", "3 kHz", "3000"),
        ("kilohertz", "3500 Hz", "3.5"),
        ("kips", "900 lbf", "0.9"),
    ],
)
async def test_unit_words_are_unprinted(name, source, want):
    text = f"Read section.txt. Compute converted = amount. Write the answer in {name} to length.txt as a number without a unit."
    q, _ = await offer(text, {SRC: f"amount: {source}\n".encode()})
    assert q and q.expected == (want + "\n").encode()
    assert not destination_line(f"Write the result in {name} to length.txt as a number and unit")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fmt",
    [
        " as a number and ft",
        " as a number, one space and m",
        " as a number followed by a space and FT",
        " as a number followed by a tab and ft",
        " as a number without any trailing text",
        " as a number with no unit and a note",
        " as a number, one space, then ft or in",
        " as a number, one space and ft if approved",
        ". Never include a number followed by one space and ft",
        " as a number only. Include a number followed by one space and ft",
        " as a number with no unit to ten decimal places",
        " as a number without units rounded down to two decimal places",
        " as a number without units rounded to two significant figures",
        " as a number in a footnote",
        ". Use only an approved reading",
    ],
)
async def test_disagreement_or_unrecognized_format_blocks_short_path(fmt):
    q, m = await offer(PROMPT.format("sum", "ft", fmt), DATA)
    assert q is None and not m.requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        ("mid and end", "mid, and end,"),
        ("mid and end", "mid and mid"),
        ("mid and end", "mid and stop"),
        ("mid and end", "mid and end if final"),
        ("Read", "Do not read"),
        ("Write", "Never write"),
        (" to length.txt", " to length.txt and backup.txt"),
        (" in ft", " in feet"),
    ],
)
async def test_no_format_normalization_bypasses_authority(change):
    instruction = PROMPT.format("sum", "ft", " as a number, one space and ft").replace(*change)
    q, m = await offer(instruction, DATA)
    assert not q and not m.promoted


def test_symbol_which_is_also_a_word_retains_its_original_spelling():
    assert destination_line("Write the result in kip to length.txt as a number and unit")

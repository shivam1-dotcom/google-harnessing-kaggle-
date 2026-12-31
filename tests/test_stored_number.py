"""Direct scalar storage is a narrowly scoped output directive."""

import pytest

from axiom.requirements import Contracts


@pytest.mark.parametrize(
    "lead", ["Store", "You shall store", "Please store the file", "Then store a new file"]
)
@pytest.mark.parametrize(
    "contents",
    [
        "with only the value",
        "containing the number to one decimal place",
        "with the result to 3 decimal places",
        "containing an integer",
    ],
)
def test_destination_before_scalar_content(lead, contents):
    c = Contracts.parse(f'Read given.csv. {lead} "out/panel a.txt" {contents}.', "/app")
    assert list(c.outputs) == ["/app/out/panel a.txt"]
    assert c.outputs["/app/out/panel a.txt"].strength == "hard"
    assert c.permit("out/panel a.txt") == "/app/out/panel a.txt"
    with pytest.raises(ValueError):
        c.permit("given.csv", explicit_update=True)


@pytest.mark.parametrize(
    "line",
    [
        "The store data.txt containing the result is a register.",
        "Store data.txt containing the result is a register.",
        "Read the data store data.txt containing the number.",
        "Store data.txt containing text from input.txt.",
        "Store data.txt containing the result if approved.",
        "Store data.txt containing the number first.txt.",
        "Store data.txt containing the value and the source.",
        "If prompted, store data.txt with the number.",
        "For example, store data.txt containing only the number.",
        "Read data.txt. Store data.txt with the number.",
        "Consult data.txt. Store data.txt with the number.",
        "Do not store data.txt with the number. Store data.txt with the number.",
        "Store data.txt with an integer under the approved policy.",
        "Store data.txt containing any arbitrary value.",
    ],
)
def test_partial_qualifiers_do_not_establish_a_destination(line):
    assert "/app/data.txt" not in Contracts.parse(line, "/app").outputs


@pytest.mark.parametrize(
    "lead", ["Never store", "Do not store the file", "You must not store", "Don't store"]
)
def test_preserve_explicit_denial(lead):
    c = Contracts.parse(lead + " listed.txt containing only the number.", "/app")
    assert "/app/listed.txt" in c.denied
    with pytest.raises(ValueError):
        c.permit("listed.txt", explicit_update=True)

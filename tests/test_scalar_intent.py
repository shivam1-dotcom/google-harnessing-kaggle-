"""A description of the format alone does not imply a lossless value transfer."""

from __future__ import annotations

import pytest

from axiom.requirements import Contracts
from axiom.transfer import Transfer


def contract(text):
    return Transfer.bind(Contracts.parse(text, "/app"), {"read_channel": "mill/read_channel"})


@pytest.mark.parametrize(
    "phrase",
    [
        "the single word the tool returns",
        "the exact returned identifier",
        "the returned result unchanged",
        "the retrieved value verbatim",
        "just the returned number",
    ],
)
def test_unambiguous_content_whole_clause(phrase):
    ask = f"Use read_channel. Create a text file named unit.txt whose entire content is {phrase}."
    assert contract(ask)
    assert contract(f"Read read_channel and put {phrase} in unit.txt.")


@pytest.mark.parametrize(
    "other",
    [
        "twice the returned value as a single number",
        "the returned value raised to the power of two as a single number",
        "the exact returned number + 7",
        "only the returned word followed by a timestamp",
        "the returned word verbatim with a header",
        "only the returned code for inspection",
        "the hash of the returned result as a single word",
        "the reciprocal of the returned value as a single number",
        "the exact returned value then a space",
        "three times the exact returned value",
        "the exact returned identifier and a signature",
        "the exact returned value (N)",
        "an explanation of the entire result",
        "the single word selected by the operator",
        "the returned code unchanged, along with a comment",
    ],
)
def test_no_transfer_derived_or_ambiguous_subject(other):
    assert contract(f"Read read_channel. Save {other} to report.txt.") is None
    assert contract(f"Read read_channel. Create a file named report.txt containing {other}.") is None


@pytest.mark.parametrize(
    "text",
    [
        "Read read_channel twice. Write only the returned value to raw.txt.",
        "Read read_channel. Write only the returned value to raw.txt with two decimals.",
        "Read read_channel. Save the result verbatim to raw.txt according to standard practice.",
        "Read read_channel. Write only the returned value to raw.txt. Subtract the tare before saving.",
        "Read read_channel and create two copies. Write only the returned value to raw.txt if possible.",
        "Read read_channel. Write only the returned value to raw.txt or raw.txt.",
        "Read read_channel. Write only the returned value to raw.txt @ noon.",
    ],
)
def test_conditions_and_partial_matches_never_repair(text):
    assert contract(text) is None
